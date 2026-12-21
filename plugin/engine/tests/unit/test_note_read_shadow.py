"""Counting a run's note reads without stopping them: the stores, the profile text, the recorder's row, the switch."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app
from scout.sandbox import broker, launch, note_reads
from scout.sandbox import note_read_shadow as shadow
from scout.sandbox import profile as sbx

TAG = "scout-0123456789abcdef"
LOG = (
    "(deny file-read-data"
    + "".join(f' (subpath "{p}")' for p in sbx.SYSTEM_LOG_TREES)
    + ")\n(deny mach-lookup"
    + "".join(f' (global-name "{n}")' for n in sbx.SYSTEM_LOG_MACH)
    + ")\n"
)
BASE = "(version 1)\n(allow default)\n" + LOG


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    for d in ("knowledge-base/people", "action-items/context", ".git"):
        (v / d).mkdir(parents=True)
    return v


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "home").mkdir()
    return {"HOME": str(tmp_path / "home")}


# -- the stores ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rel", "kind"),
    [
        ("knowledge-base/people/a.md", "notes"),
        ("Knowledge-Base/people/a.md", "notes"),
        ("action-items/context/a.md", "notes"),
        (".git/objects/aa/bb", "git"),
        ("knowledge-base.md", "front_page"),
        (".scout-inbox/x.md", "policy"),
        ("diary/2026/a.md", "policy"),
        ("notes/a-secretish.md", "policy"),
        ("notes/deep/a-secretish.md", None),
        (".scout-logs/run.log", None),
        ("action-items/today.md", None),
        ("scripts/x.sh", None),
    ],
)
def test_the_stores_are_the_trees_git_the_front_page_and_the_policy(vault, env, rel, kind) -> None:
    (vault / "scout-config.yaml").write_text(
        "privacy:\n  local_only_add: ['diary/**']\n  visibility_defaults:\n"
        "    - {glob: 'notes/*-secretish.md', visibility: private}\n"
    )
    where, problem = note_reads.stores(vault, env)
    assert problem is None
    assert note_reads.store_of(f"{vault.resolve()}/{rel}", where) == kind


def test_an_unreadable_policy_leaves_the_fixed_stores_and_says_so(vault, env, monkeypatch) -> None:
    def refuse(_vault):
        raise RuntimeError("quotes the owner's config")

    monkeypatch.setattr("scout.kb.privacy.load_policy", refuse)
    where, problem = note_reads.stores(vault, env)
    assert {s.kind for s in where} == {"notes", "git", "front_page"}
    assert problem == "the privacy policy's folders are left out (RuntimeError)"


def test_a_config_that_cant_be_decoded_is_an_unreadable_policy(vault, env) -> None:
    (vault / "scout-config.yaml").write_bytes(b"\xff\xfe\x00")
    assert "left out" in (note_reads.stores(vault, env)[1] or "")


@pytest.mark.parametrize(
    ("glob", "path", "hit"),
    [
        ("a/**", "a/b/c.md", True),
        ("a/*/b/**", "a/x/b/c", True),
        ("a/*/b/**", "a/x/y/b/c", False),
        ("**/c.md", "c.md", True),
        ("**/c.md", "a/b/c.md", True),
        ("a?.md", "ab.md", True),
        ("a?.md", "a/.md", False),
    ],
)
def test_a_policy_glob_as_a_regex(glob, path, hit) -> None:
    assert bool(re.search(note_reads._glob_regex("/v", glob), f"/v/{path}")) is hit


# -- the profile text ----------------------------------------------------------------------------------------------


def test_the_reports_go_before_every_rule_the_profile_has(vault, env) -> None:
    base = BASE + '(deny file-read-data (subpath "/x"))\n'
    text = note_reads.with_reports(base, note_reads.stores(vault, env)[0], TAG)
    report = text.index("(with report)")
    assert text.index("(allow default)") < report < text.index('(deny file-read-data (subpath "/x"))')
    assert f'(with message "{TAG}")' in text


def test_a_read_deny_that_names_only_the_broad_operation_turns_reports_off(vault, env) -> None:
    where = note_reads.stores(vault, env)[0]
    for broad in (
        '(deny file-read* (subpath "/x"))\n',
        '(deny file* (with no-log) (subpath "/x"))\n',
        "(deny default)\n",
    ):
        with pytest.raises(sbx.ProfileError, match="don't name file-read-data"):
            note_reads.with_reports(BASE + broad, where, TAG)
    paired = BASE + '(deny file-read* (subpath "/x"))\n(deny file-read-data (subpath "/x"))\n'
    assert "(with report)" in note_reads.with_reports(paired, where, TAG)
    assert note_reads.unreported_denies(BASE + '(deny file-read* file-read-data (subpath "/x"))') == 0


@pytest.mark.parametrize("bad", ["(version 1)\n", BASE + "(allow default)\n", BASE + "(deny file-read* (", BASE + ")"])
def test_a_profile_it_doesnt_know_is_refused(vault, env, bad) -> None:
    with pytest.raises(sbx.ProfileError):
        note_reads.with_reports(bad, note_reads.stores(vault, env)[0], TAG)


def test_no_reports_for_a_run_that_could_read_them_back(vault, env) -> None:
    where = note_reads.stores(vault, env)[0]
    lines = LOG.splitlines()
    for text in ("", lines[0], lines[1], LOG.replace(' (global-name "com.apple.logd.events")', "")):
        with pytest.raises(sbx.ProfileError, match="system log"):
            note_reads.with_reports(f"(version 1)\n(allow default)\n{text}", where, TAG)


def test_a_bad_tag_or_no_store_is_refused() -> None:
    store = [note_reads.Store("notes", "subpath", "/v")]
    with pytest.raises(sbx.ProfileError, match="tag"):
        note_reads.with_reports(BASE, store, 'x") (allow')
    with pytest.raises(sbx.ProfileError, match="no note store"):
        note_reads.with_reports(BASE, [], TAG)


def test_todays_run_profile_passes_the_check(vault, env) -> None:
    text = sbx.render(sbx.build_rules(vault, env))
    assert note_reads.unreported_denies(text) == 0
    assert note_reads.closes_the_system_log(text)


# -- the switch ----------------------------------------------------------------------------------------------------


def test_the_switch_is_off_unless_the_file_says_shadow(env) -> None:
    assert launch.note_reads(env) == "off"
    path = launch.set_note_reads("shadow", env)
    assert launch.note_reads(env) == "shadow"
    for bad in ('{"note_reads": "deny"}', '{"note_reads": ["shadow"]}', '["shadow"]', "{", ""):
        path.write_text(bad)
        assert launch.note_reads(env) == "off"
    with pytest.raises(ValueError):
        launch.set_note_reads("deny", env)


def test_each_switch_keeps_the_other(env) -> None:
    launch.set_note_reads("shadow", env)
    launch.set_switch(False, env)
    launch.set_note_reads("off", env)
    path = launch.set_switch(True, env)
    assert json.loads(path.read_text()) == {"note_reads": "off", "scheduled_runs": True}


# -- one line of the log -------------------------------------------------------------------------------------------


def _line(message: str) -> str:
    return json.dumps({"eventMessage": message})


def test_parse() -> None:
    assert shadow.parse(_line(f"Sandbox: head(12) allow file-read-data /v/a b.md\n{TAG}"), TAG) == shadow.Report(
        "head", 12, "/v/a b.md", 1
    )
    many = shadow.parse(_line(f"7 duplicate reports for Sandbox: my (x)(3) allow file-read-data /v\n{TAG}"), TAG)
    assert many == shadow.Report("my (x)", 3, "/v", 7)
    for other in (
        "not json", "[]", json.dumps({}), _line("Sandbox: head(12) allow file-read-data /v/a.md"),
        _line("Sandbox: head(12) allow file-read-data /v/a.md\nscout-ffffffffffffffff"),
        _line(f"Sandbox: head(12) deny(1) file-read-data /v/a.md\n{TAG}"),
    ):  # fmt: skip
        assert shadow.parse(other, TAG) is None


def test_a_program_of_the_runs_own_is_other() -> None:
    assert shadow._program_label("ls") == "ls"
    assert shadow._program_label("Python") == "python"
    assert shadow._program_label("acme-notes") == "other"
    assert shadow._program_label("../ls") == "other"


# -- the recorder --------------------------------------------------------------------------------------------------


@pytest.fixture
def recorder(vault, env, tmp_path) -> shadow.Recorder:
    folder = tmp_path / "scout-broker.t1"
    folder.mkdir(mode=0o700)
    rec = shadow.Recorder(vault, folder, env, os.getpid())
    rec.prepare()
    return rec


def _read(rec: shadow.Recorder, program: str, pid: int, rel: str, n: int = 1, now: float = 0.0) -> None:
    """One line as the kernel writes it, through the parser."""
    many = f"{n} duplicate reports for " if n > 1 else ""
    path = f"{rec.where[0].path.removesuffix('/knowledge-base')}/{rel}"
    report = shadow.parse(_line(f"{many}Sandbox: {program}({pid}) allow file-read-data {path}\n{rec.tag}"), rec.tag)
    assert report is not None
    rec.count(report, now=now)


def test_claudes_reads_are_told_from_its_commands(recorder, monkeypatch) -> None:
    # wrapper W -> launcher 50 -> claude 60 (a session leader) -> a shell 70 (a leader too) -> grep 71, same program
    parents = {50: os.getpid(), 60: 50, 70: 60, 71: 70, 90: 1}
    monkeypatch.setattr(shadow.Tree, "_parents", staticmethod(lambda: parents))
    monkeypatch.setattr(shadow.Tree, "_leader", staticmethod(lambda pid: pid in (60, 70, 90)))
    _read(recorder, "2.1.7", 60, "knowledge-base/a.md")
    _read(recorder, "2.1.7", 71, "knowledge-base/a.md")
    _read(recorder, "2.1.7", 70, "knowledge-base")
    _read(recorder, "2.1.7", 90, ".git/HEAD")  # not below the wrapper
    _read(recorder, "head", 72, "knowledge-base/a.md", n=3)
    assert recorder.counts.to_json() == {
        "claude": {"notes": {"read": 1}},
        "others": {
            "claude (started by the run)": {"git": {"read": 1}, "notes": {"list": 1, "read": 1}},
            "head": {"notes": {"read": 3}},
        },
    }


def test_without_a_wrapper_nothing_is_claudes_own() -> None:
    assert shadow.Tree(None).is_main(os.getpid(), "x") is False
    assert shadow.Tree._leader(2**30) is False
    assert shadow.Tree._parents()[os.getpid()] == os.getppid()


class _Stream:
    """A log stream that closes when asked."""

    stdin = None

    def wait(self, _timeout: float | None = None) -> int:
        return 0


def _finish(rec: shadow.Recorder, monkeypatch, *, applied=True, ended=False, beat=True) -> dict:
    rec.stream = _Stream()
    if ended:
        rec.ended.set()
    monkeypatch.setattr(rec, "_beat", lambda _limit: beat)
    if applied:
        (rec.dir / shadow.APPLIED_FILE).write_text("x")
    rec.finish()
    return json.loads((shadow.rows_dir(rec.env) / f"{rec.run}.json").read_text())


def test_a_run_with_no_read_reported_says_none_seen(recorder, monkeypatch) -> None:
    row = _finish(recorder, monkeypatch)
    assert (row["status"], row["reasons"], row["others"]) == ("none_seen", [], {})


def test_a_run_whose_profile_didnt_report_is_not_recorded(recorder, monkeypatch) -> None:
    assert _finish(recorder, monkeypatch, applied=False)["status"] == "not_recorded"


@pytest.mark.parametrize(("ended", "beat", "why"), [(True, True, "stopped being followed"), (False, False, "end")])
def test_a_log_that_ended_or_lost_the_last_read_is_not_recorded(recorder, monkeypatch, ended, beat, why) -> None:
    row = _finish(recorder, monkeypatch, ended=ended, beat=beat)
    assert row["status"] == "not_recorded" and why in row["reasons"][0]


def test_reads_seen_in_a_burst_are_kept_with_the_reason(recorder, monkeypatch) -> None:
    for _ in range(shadow.BURST_PER_S):
        _read(recorder, "head", 72, "knowledge-base/a.md", now=5.0)
    row = _finish(recorder, monkeypatch)
    assert row["status"] == "reads_seen" and any("faster" in r for r in row["reasons"])


def test_a_missed_python_read_is_counted_and_not_a_problem(recorder, monkeypatch) -> None:
    monkeypatch.setattr(recorder, "_read_and_see", lambda name, *_a: name == shadow.BEAT)
    limit = shadow.Limit(5)
    assert recorder._beat(limit) is True and recorder._beat(limit) is True
    row = _finish(recorder, monkeypatch)
    assert row["test_reads"] == {"apple": {"made": 2, "seen": 2}, "python": {"made": 2, "seen": 0}}
    assert (row["status"], row["reasons"]) == ("none_seen", [])


def test_the_row_names_no_path(recorder, monkeypatch, vault) -> None:
    _read(recorder, "acme-tool", 72, "knowledge-base/people/sam-smith.md")
    text = json.dumps(_finish(recorder, monkeypatch))
    assert "sam-smith" not in text and "acme" not in text and str(vault) not in text


def test_a_log_that_never_starts_is_said(recorder, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "READY_TIMEOUT_S", 0.0)
    monkeypatch.setattr(recorder, "_read_and_see", lambda *_a: False)
    recorder._beats()
    assert recorder.problems == ["the system log couldn't be followed"]
    assert (recorder.dir / shadow.TAG_FILE).read_text() == ""  # `broker profile` stops waiting


def test_a_beat_missed_during_the_run_is_said(recorder, monkeypatch) -> None:
    answers = iter([True, False])
    monkeypatch.setattr(recorder, "_read_and_see", lambda *_a: True)

    def beat(_limit):
        answer = next(answers)
        if not answer:
            recorder.stop.set()
        return answer

    monkeypatch.setattr(shadow, "BEAT_EVERY_S", 0.0)
    monkeypatch.setattr(recorder, "_beat", beat)
    recorder._beats()
    assert recorder.problems == ["a test read during the run was missing from the log"]


def test_start_only_when_the_owner_said_shadow_and_never_raises(vault, env, tmp_path, monkeypatch, capsys) -> None:
    folder = tmp_path / "scout-broker.t2"
    folder.mkdir()
    assert shadow.start(vault, folder, env, None) is None
    launch.set_note_reads("shadow", env)

    def boom(_self):
        raise OSError("no")

    monkeypatch.setattr(shadow.Recorder, "start", boom)
    assert shadow.start(vault, folder, env, None) is None
    assert shadow.tighten(vault, folder, BASE, env) == BASE  # at once: the empty tag says there is nothing to wait for
    monkeypatch.setattr(shadow.Recorder, "finish", boom)
    shadow.finish(None)
    shadow.finish(shadow.Recorder(vault, folder, env, None))
    out = capsys.readouterr().out
    assert "aren't recorded" in out and "wasn't finished" in out


@pytest.fixture
def fake_log(tmp_path: Path, monkeypatch):
    """A stand-in for macOS's log: `log stream` follows a file, and a test read appends its line there."""
    lines = tmp_path / "log-lines"
    lines.write_text('Filtering the log data using "x"\n')
    program = tmp_path / "log"
    program.write_text(f"#!/bin/sh\nexec tail -n +1 -f '{lines}'\n")
    program.chmod(0o755)
    monkeypatch.setattr(shadow, "LOG", str(program))

    def write(tag: str, path: Path, program: str = "head", pid: int = 2**22) -> None:
        with lines.open("a") as f:
            f.write(_line(f"Sandbox: {program}({pid}) allow file-read-data {path.resolve()}\n{tag}") + "\n")

    monkeypatch.setattr(shadow, "_canary_read", lambda folder, name, tag, *_a: write(tag, folder / name))
    return write


def test_a_whole_run(vault, env, tmp_path, fake_log, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "BEAT_EVERY_S", 0.05)
    launch.set_note_reads("shadow", env)
    folder = tmp_path / "scout-broker.t9"
    folder.mkdir(mode=0o700)
    rec = shadow.start(vault, folder, env, os.getpid())
    assert rec is not None
    row = shadow.rows_dir(env) / "scout-broker.t9.json"
    assert json.loads(row.read_text())["status"] == "not_recorded"  # what a killed broker leaves
    assert shadow._wait_for(folder / shadow.TAG_FILE, 15)
    note = vault / "knowledge-base" / "people" / "a.md"
    note.write_text("x")
    fake_log(rec.tag, note)
    fake_log(rec.tag, note.parent, "ls")
    (folder / shadow.APPLIED_FILE).write_text("x")
    shadow.finish(rec)
    got = json.loads(row.read_text())
    assert got["others"] == {"head": {"notes": {"read": 1}}, "ls": {"notes": {"list": 1}}}
    assert got["status"] == "reads_seen" and got["test_reads"]["python"]["seen"] >= 1
    assert got["reasons"] == ["Claude's own reads couldn't be told apart from its commands'"]
    assert rec.stream.poll() is not None  # the log isn't followed any longer


def test_a_log_program_that_ends_at_once_is_not_recorded(vault, env, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "LOG", shutil.which("false"))
    monkeypatch.setattr(shadow, "_canary_read", lambda *_a: None)
    launch.set_note_reads("shadow", env)
    folder = tmp_path / "scout-broker.t8"
    folder.mkdir(mode=0o700)
    rec = shadow.start(vault, folder, env, None)
    assert shadow._wait_for(folder / shadow.TAG_FILE, 15) and (folder / shadow.TAG_FILE).read_text() == ""
    shadow.finish(rec)
    row = json.loads((shadow.rows_dir(env) / "scout-broker.t8.json").read_text())
    assert (row["status"], row["reasons"]) == ("not_recorded", ["the system log couldn't be followed"])


# -- `broker profile`'s side ---------------------------------------------------------------------------------------


def test_tighten_gives_the_profile_back_as_it_came_on_any_trouble(vault, env, tmp_path, monkeypatch) -> None:
    folder = tmp_path / "scout-broker.t3"
    folder.mkdir()
    assert shadow.tighten(vault, folder, BASE, env) == BASE  # off
    launch.set_note_reads("shadow", env)
    monkeypatch.setattr(shadow, "START_LIMIT_S", 0.2)
    assert shadow.tighten(vault, folder, BASE, env) == BASE  # the log isn't being followed
    assert shadow._skipped(folder) == shadow.START_RAN_OUT
    monkeypatch.setattr(shadow, "START_LIMIT_S", 30.0)
    monkeypatch.setattr(shadow, "SEEN_TIMEOUT_S", 0.0)
    (folder / shadow.TAG_FILE).write_text(TAG + "\n")
    assert shadow.tighten(vault, folder, "(version 1)", env) == "(version 1)"  # a profile it can't report from
    monkeypatch.setattr(sbx, "self_test", lambda _t, **_k: "no")
    assert shadow.tighten(vault, folder, BASE, env) == BASE  # the self-test fails
    monkeypatch.setattr(sbx, "self_test", lambda _t, **_k: None)
    monkeypatch.setattr(broker, "python_starts", lambda *_a, **_k: None)
    monkeypatch.setattr(shadow.backend, "current", lambda: _Wrap())
    assert shadow.tighten(vault, folder, BASE, env) == BASE  # the test read never shows up
    assert not (folder / shadow.APPLIED_FILE).exists()
    assert "missing from the log" in (shadow._skipped(folder) or "")
    (folder / shadow.SEEN_FILE).write_text("seen")
    assert "(with report)" in shadow.tighten(vault, folder, BASE, env)
    assert (folder / shadow.APPLIED_FILE).exists()


# -- a step that hangs, and a log that says nothing ------------------------------------------------------------------


@pytest.fixture
def silent_log(tmp_path: Path, monkeypatch) -> None:
    program = tmp_path / "log"
    program.write_text("#!/bin/sh\nexec sleep 300\n")
    program.chmod(0o755)
    monkeypatch.setattr(shadow, "LOG", str(program))
    monkeypatch.setattr(shadow, "_canary_read", lambda *_a: None)


def _started(vault: Path, env: dict[str, str], tmp_path: Path, name: str) -> tuple[Path, shadow.Recorder]:
    launch.set_note_reads("shadow", env)
    folder = tmp_path / name
    folder.mkdir(mode=0o700)
    rec = shadow.start(vault, folder, env, os.getpid())
    assert rec is not None
    return folder, rec


def _the_row(env: dict[str, str], rec: shadow.Recorder) -> dict:
    return json.loads((shadow.rows_dir(env) / f"{rec.run}.json").read_text())


def test_a_log_that_says_nothing_gives_the_run_its_own_profile(vault, env, tmp_path, silent_log, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "READY_TIMEOUT_S", 0.3)
    folder, rec = _started(vault, env, tmp_path, "scout-broker.s1")
    begun = time.monotonic()
    assert shadow.tighten(vault, folder, BASE, env) == BASE
    assert time.monotonic() - begun < shadow.START_LIMIT_S  # the recorder's word, not the overall limit, ended it
    shadow.finish(rec)
    row = _the_row(env, rec)
    assert (row["status"], row["reasons"]) == ("not_recorded", ["the system log couldn't be followed"])


def test_a_log_that_falls_silent_ends_within_the_limit(vault, env, tmp_path, silent_log, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "END_LIMIT_S", 3.0)
    _folder, rec = _started(vault, env, tmp_path, "scout-broker.s2")
    (rec.dir / shadow.APPLIED_FILE).write_text("x")
    begun = time.monotonic()
    shadow.finish(rec)
    assert time.monotonic() - begun < 13
    row = _the_row(env, rec)
    assert row["status"] == "not_recorded"
    assert "the test read at the end of the run was missing from the log" in row["reasons"]
    assert rec.stream is None or rec.stream.poll() is not None


def test_a_log_program_that_wont_end_is_killed(recorder, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "CLOSE_S", 0.2)
    recorder.stream = subprocess.Popen(
        ["/bin/sh", "-c", "trap '' TERM HUP; echo up; while :; do sleep 1; done"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, start_new_session=True,
    )  # fmt: skip
    assert recorder.stream.stdout is not None and recorder.stream.stdout.readline() == "up\n"
    recorder._close(shadow.Limit(20))
    assert recorder.stream.poll() == -9


def test_a_step_that_hangs_at_the_start_holds_nothing_up(vault, env, tmp_path, monkeypatch) -> None:
    """The vault's policy is read with no limit of its own, by the broker and by `broker profile`."""
    go = threading.Event()
    monkeypatch.setattr(note_reads, "stores", lambda *_a: (go.wait(60), ([], None))[1])
    monkeypatch.setattr(shadow, "START_LIMIT_S", 0.5)
    monkeypatch.setattr(shadow, "END_LIMIT_S", 0.5)
    begun = time.monotonic()
    folder, rec = _started(vault, env, tmp_path, "scout-broker.s3")  # the broker goes on to answer the run
    (folder / shadow.TAG_FILE).write_text(TAG + "\n")
    assert shadow.tighten(vault, folder, BASE, env) == BASE
    shadow.finish(rec)
    assert time.monotonic() - begun < 20
    row = _the_row(env, rec)
    assert row["status"] == "not_recorded" and {shadow.START_RAN_OUT, shadow.END_RAN_OUT} <= set(row["reasons"])
    go.set()
    assert rec.worker is not None
    rec.worker.join(20)


def test_the_end_of_a_run_cuts_a_test_read_short_without_counting_it(recorder, monkeypatch) -> None:
    monkeypatch.setattr(shadow, "_canary_read", lambda *_a: None)
    threading.Timer(0.2, lambda: (recorder.stop.set(), _wake(recorder))).start()
    begun = time.monotonic()
    assert recorder._beat(shadow.Limit(60, recorder.stop)) is None
    assert time.monotonic() - begun < shadow.PYTHON_BEAT_TIMEOUT_S + shadow.END_TIMEOUT_S
    assert not recorder.test_reads["apple"] and not recorder.test_reads["python"]


def _wake(rec: shadow.Recorder) -> None:
    with rec.changed:
        rec.changed.notify_all()


def test_a_report_after_the_row_isnt_counted(recorder, monkeypatch) -> None:
    _finish(recorder, monkeypatch)
    _read(recorder, "head", 72, "knowledge-base/a.md")
    assert recorder.counts.to_json() == {"claude": {}, "others": {}}


class _Wrap:
    def wrap(self, _profile, _argv):
        return ["/usr/bin/true"]


# -- what the owner reads ------------------------------------------------------------------------------------------


def _row(env, name: str, status: str, *, days: int = 0, others=None, reasons=(), tests=(2, 1)) -> None:
    folder = shadow.rows_dir(env)
    folder.mkdir(parents=True, exist_ok=True)
    started = (datetime.now(UTC) - timedelta(days=days)).isoformat()
    row = {
        "run": name, "started": started, "status": status, "others": others or {}, "reasons": list(reasons),
        "test_reads": {"apple": {"made": 1, "seen": 1}, "python": {"made": tests[0], "seen": tests[1]}},
    }  # fmt: skip
    (folder / f"{name}.json").write_text(json.dumps(row))


def test_the_summary_keeps_the_kinds_of_run_apart(env) -> None:
    _row(env, "a", "none_seen")
    _row(env, "b", "reads_seen", others={"head": {"notes": {"read": 2}}})
    _row(env, "c", "reads_seen", others={"head": {"notes": {"read": 1}}}, reasons=["x"])
    _row(env, "d", "not_recorded", reasons=["x"])
    _row(env, "e", "reads_seen", others={"grep": {"notes": {"read": 9}}}, reasons=[shadow.BURST])
    _row(env, "old", "none_seen", days=30)
    (shadow.rows_dir(env) / "bad.json").write_text("{")
    got = shadow.summary(shadow.rows(env, since=datetime.now(UTC) - timedelta(days=7)))
    burst = got.pop("bursts")
    assert [b["others"] for b in burst] == [{"grep": {"notes": {"read": 9}}}] and burst[0]["started"]
    assert got == {
        "runs": {"reads_seen": 3, "none_seen": 1, "not_recorded": 1},
        "others": {"grep": {"notes": {"read": 9}}, "head": {"notes": {"read": 3}}},
        "reasons": {"x": 2, shadow.BURST: 1},
        "test_reads": {"apple": {"made": 5, "seen": 5}, "python": {"made": 10, "seen": 5}},
    }
    assert len(shadow.rows(env)) == 6
    assert shadow.rows({"HOME": "/nonexistent"}) == []


def test_old_rows_are_pruned(env) -> None:
    _row(env, "old", "none_seen")
    _row(env, "new", "none_seen")
    old = shadow.rows_dir(env) / "old.json"
    os.utime(old, (0, 0))
    shadow._prune(shadow.rows_dir(env))
    assert [p.name for p in shadow.rows_dir(env).iterdir()] == ["new.json"]


def test_the_command(env, monkeypatch) -> None:
    monkeypatch.setenv("HOME", env["HOME"])
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    run = CliRunner().invoke
    assert run(app, ["sandbox", "note-reads", "deny"]).exit_code == 2
    res = run(app, ["sandbox", "note-reads", "shadow"])
    assert res.exit_code == 0 and "system log" in res.output
    _row(env, "b", "reads_seen", others={"head": {"notes": {"read": 2}}}, reasons=["why", shadow.BURST])
    res = run(app, ["sandbox", "note-reads"])
    assert "note reads: shadow" in res.output and "head: notes read 2" in res.output and "1 × why" in res.output
    assert "1 runs with reads seen" in res.output and "a minimum" in res.output
    assert "Scout's Python: 1 of 2 reported" in res.output and "in a burst" in res.output
    assert json.loads(run(app, ["sandbox", "note-reads", "--json"]).output)["runs"]["reads_seen"] == 1
    monkeypatch.setenv("SCOUT_MODE", "briefing")
    assert run(app, ["sandbox", "note-reads", "off"]).exit_code == 2
    assert launch.note_reads(env) == "shadow"
