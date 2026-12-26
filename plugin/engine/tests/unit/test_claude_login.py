"""scout.claude_login and `scoutctl auth login | status --json`'s login block ("Sign in to Claude again").

`claude` is never run for real: `claude auth status` is a canned answer, and `claude auth login` is a
fake CLI written per test. Emails and organization ids are made up; no test reads or writes a real
credential, and HOME is a per-test temp dir.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import claude_auth, claude_login
from scout import claude_sign_in as si
from scout.cli import app
from scout.kb import hook_paths

NOW = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
ENDS = datetime(2026, 12, 30, 10, 0, tzinfo=UTC)
STATUS_OK = {
    "loggedIn": True,
    "authMethod": "claude.ai",
    "loginExpiresAt": "2026-12-30T10:00:00.000Z",
    "email": "alex@example.com",
    "orgId": "org-fake-a",
    "orgName": "Example Org",
    "subscriptionType": "max",
}

runner = CliRunner()


def _run_returning(stdout: str = "", *, raises: BaseException | None = None, seen: dict | None = None):
    def run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        if seen is not None:
            seen["argv"] = argv
            seen.update(kw)
        if raises is not None:
            raise raises
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    return run


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    return h


# --- reading the login ---------------------------------------------------------------


def test_reads_a_claude_ai_login() -> None:
    st = claude_login.read_login_state("claude", run=_run_returning(json.dumps(STATUS_OK)), now=NOW)
    assert st.method == "claude.ai" and st.logged_in is True
    assert st.ends_at == ENDS
    assert st.email == "alex@example.com" and st.org_id == "org-fake-a"
    assert st.problem is None and st.checked_at == NOW
    d = st.to_dict(NOW)
    assert d == {
        "method": "claude.ai",
        "logged_in": True,
        "ends_at": "2026-12-30T10:00:00Z",
        "days_left": 5,
        "checked_at": "2026-12-25T10:00:00Z",
        "email": "alex@example.com",
        "problem": None,
    }
    assert "org-fake" not in json.dumps(d) and "Example Org" not in json.dumps(d)


def test_the_status_call_has_no_token_and_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-api-key-not-real")
    seen: dict = {}
    claude_login.read_login_state("/x/claude", run=_run_returning(json.dumps(STATUS_OK), seen=seen), now=NOW)
    assert seen["argv"] == ["/x/claude", "auth", "status", "--json"]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in seen["env"] and "ANTHROPIC_API_KEY" not in seen["env"]
    assert seen["timeout"] == claude_login.STATUS_TIMEOUT_SECONDS == 30


@pytest.mark.parametrize(
    ("stdout", "raises", "problem"),
    [
        ("", None, "status_failed"),
        ("not json", None, "status_failed"),
        ("[]", None, "status_failed"),
        ('{"loggedIn": "yes"}', None, "status_failed"),
        ("", subprocess.TimeoutExpired(["claude"], 30), "status_timeout"),
        ("", FileNotFoundError(2, "No such file"), "no_claude"),
        ("", PermissionError(13, "Permission denied"), "status_failed"),
    ],
)
def test_an_unreadable_status_is_unknown(stdout: str, raises: BaseException | None, problem: str) -> None:
    st = claude_login.read_login_state("claude", run=_run_returning(stdout, raises=raises), now=NOW)
    assert st.method == "unknown" and st.logged_in is False and st.ends_at is None
    assert st.problem == problem


def test_signed_out_and_unknown_methods_are_kept() -> None:
    out = claude_login.read_login_state(
        "claude", run=_run_returning('{"loggedIn": false, "authMethod": "none"}'), now=NOW
    )
    assert out.method == "none" and out.logged_in is False and out.ends_at is None and out.problem is None
    future = claude_login.read_login_state(
        "claude", run=_run_returning('{"loggedIn": true, "authMethod": "future_thing"}'), now=NOW
    )
    assert future.method == "future_thing"


def test_a_bad_end_date_reads_as_unknown_date() -> None:
    raw = dict(STATUS_OK, loginExpiresAt="soon")
    st = claude_login.read_login_state("claude", run=_run_returning(json.dumps(raw)), now=NOW)
    assert st.method == "claude.ai" and st.ends_at is None
    naive = dict(STATUS_OK, loginExpiresAt="2026-12-30T10:00:00")
    st = claude_login.read_login_state("claude", run=_run_returning(json.dumps(naive)), now=NOW)
    assert st.ends_at is None


def test_days_left_counts_whole_days_and_goes_negative() -> None:
    st = claude_login.read_login_state("claude", run=_run_returning(json.dumps(STATUS_OK)), now=NOW)
    assert st.days_left(NOW) == 5
    assert st.days_left(datetime(2027, 1, 2, 10, 0, tzinfo=UTC)) == -3


# --- the record ----------------------------------------------------------------------


def _state() -> claude_auth.LoginState:
    return claude_login.read_login_state("claude", run=_run_returning(json.dumps(STATUS_OK)), now=NOW)


def test_record_round_trip(home: Path) -> None:
    claude_auth.record_login_state(_state(), source="auth-status", home=home)
    path = claude_auth.login_state_path(home)
    assert path == home / ".local" / "state" / "scout" / "scout-claude-login.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw) == {"schema_version", "checked_at", "method", "ends_at", "source"}
    text = path.read_text(encoding="utf-8")
    assert "alex@" not in text and "org-fake" not in text
    rec = claude_auth.read_login_record(home)
    assert rec == claude_auth.LoginRecord(1, NOW, "claude.ai", ENDS, "auth-status")


def test_an_unwritable_store_is_reported_not_raised(home: Path) -> None:
    (home / ".local").write_text("a file where the folder goes", encoding="utf-8")
    assert claude_auth.record_login_state(_state(), source="auth-status", home=home) is False
    assert claude_auth.read_login_record(home) is None


def test_unknown_is_never_recorded(home: Path) -> None:
    unknown = claude_login.read_login_state("claude", run=_run_returning("garbage"), now=NOW)
    claude_auth.record_login_state(unknown, source="auth-status", home=home)
    assert not claude_auth.login_state_path(home).exists()
    assert claude_auth.read_login_record(home) is None


def test_a_scheduled_run_never_writes_the_record(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A run that runs `scoutctl auth status` (health's own advice) reads the run's login, not the owner's,
    # and a fake `claude` could forge a far end date to silence the login-ending warning.
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "this command runs inside a scheduled run")
    assert claude_auth.record_login_state(_state(), source="auth-status", home=home) is False
    assert not claude_auth.login_state_path(home).exists()

    def broken(env: object, vault: object) -> str | None:
        raise RuntimeError("no process table")

    monkeypatch.setattr(broker, "scheduled_caller", broken)
    assert claude_auth.record_login_state(_state(), source="auth-status", home=home) is False


def test_an_unknown_source_is_refused(home: Path) -> None:
    with pytest.raises(ValueError):
        claude_auth.record_login_state(_state(), source="somewhere", home=home)


@pytest.mark.parametrize(
    "text",
    [
        "garbage",
        "[]",
        '{"schema_version": 1}',
        '{"schema_version": 1, "checked_at": "2026-12-25T10:00:00Z", "method": 3, "ends_at": null, "source": "x"}',
        '{"schema_version": 1, "checked_at": "2026-12-25T10:00:00", "method": "claude.ai", "ends_at": null,'
        ' "source": "auth-status"}',
        '{"schema_version": 1, "checked_at": "2026-12-25T10:00:00Z", "method": "claude.ai", "ends_at": "later",'
        ' "source": "auth-status"}',
        '{"schema_version": "1", "checked_at": "2026-12-25T10:00:00Z", "method": "claude.ai", "ends_at": null,'
        ' "source": "auth-status"}',
    ],
)
def test_a_malformed_record_reads_as_none(home: Path, text: str) -> None:
    path = claude_auth.login_state_path(home)
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    assert claude_auth.read_login_record(home) is None


def test_the_login_record_is_an_owner_store() -> None:
    assert claude_auth.LOGIN_STATE_NAME == "scout-claude-login.json"
    assert claude_auth.LOGIN_STATE_NAME in hook_paths.OWNER_STATE_NAMES


# --- `scoutctl auth status --json` ---------------------------------------------------


def test_auth_status_json_has_the_login_block_and_records_it(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")
    state = _state()
    monkeypatch.setattr(claude_login, "read_login_state", lambda *_a, **_k: state)
    res = runner.invoke(app, ["auth", "status", "--json"])
    out = json.loads(res.stdout)
    assert out["mode"] == "login"
    assert out["login"]["ends_at"] == "2026-12-30T10:00:00Z" and out["login"]["email"] == "alex@example.com"
    rec = claude_auth.read_login_record(home)
    assert rec is not None and rec.source == "auth-status" and rec.ends_at == ENDS


def test_auth_status_in_a_scheduled_run_skips_the_login_read(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Health tells a run to run `scoutctl auth status`: it must not start `claude auth status` (and `ps`) for a
    # login that isn't the owner's, nor write the record; the rest of the status stays.
    from scout.sandbox import broker

    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")
    calls: list[int] = []

    def run(env: object, vault: object) -> str | None:
        calls.append(1)
        return "this command runs inside a scheduled run"

    def no_read(*_a: Any, **_k: Any) -> claude_auth.LoginState:
        raise AssertionError("the login was read")

    monkeypatch.setattr(broker, "scheduled_caller", run)
    monkeypatch.setattr(claude_login, "read_login_state", no_read)
    res = runner.invoke(app, ["auth", "status", "--json"])
    out = json.loads(res.stdout)
    assert out["mode"] == "login" and out["login"] is None
    assert not claude_auth.login_state_path(home).exists()
    assert len(calls) == 1


def test_auth_status_checks_the_owner_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")
    calls: list[int] = []

    def owner(env: object, vault: object) -> str | None:
        calls.append(1)
        return None

    monkeypatch.setattr(broker, "scheduled_caller", owner)
    state = _state()
    monkeypatch.setattr(claude_login, "read_login_state", lambda *_a, **_k: state)
    res = runner.invoke(app, ["auth", "status", "--json"])
    assert json.loads(res.stdout)["login"]["ends_at"] == "2026-12-30T10:00:00Z"
    assert claude_auth.read_login_record(home) is not None
    assert len(calls) == 1


def test_other_status_documents_have_no_login_read() -> None:
    store = claude_auth.FileTokenStore(Path("/nonexistent/claude-oauth-token"))
    assert claude_auth.status(store, now=NOW).to_dict()["login"] is None


# --- the fake `claude` for `auth login` ----------------------------------------------
#
# `auth status --json` prints FAKE_STATUS_FILE. `auth login` needs a terminal, like the real one: it
# draws the browser text, then (by FAKE_LOGIN_MODE) succeeds, fails, or hangs. On success it copies
# FAKE_STATUS_AFTER over FAKE_STATUS_FILE (the new login) and waits for Enter, as the CLI does.

URL = "https://claude.ai/oauth/authorize?code=true&client_id=fake-client&state=fake-state"
FAKE_LOGIN = textwrap.dedent(
    """\
    #!{python}
    import os, shutil, sys, time
    mode = os.environ.get("FAKE_LOGIN_MODE", "ok")
    log = os.environ.get("FAKE_CLAUDE_LOG")
    def note(text):
        if log:
            with open(log, "a") as f:
                f.write(text + "\\n")
    note(repr(sys.argv[1:]) + " token=" + os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "-")
         + " api_key=" + str("ANTHROPIC_API_KEY" in os.environ))
    if sys.argv[1:3] == ["auth", "status"]:
        with open(os.environ["FAKE_STATUS_FILE"]) as f:
            sys.stdout.write(f.read())
        sys.exit(0)
    assert sys.argv[1:3] == ["auth", "login"], sys.argv
    if not os.isatty(0):
        print("Raw mode is not supported on the current process.stdin", file=sys.stderr); sys.exit(3)
    out = sys.stdout
    out.write("\\x1b[?25l\\x1b[2mOpening browser to sign in\\u2026\\x1b[22m\\r\\n")
    out.write("Browser didn't open? Use the url below to sign in\\r\\n")
    out.write("\\x1b]8;;{url}\\x07{url}\\x1b]8;;\\x07\\r\\n")
    out.write("Paste code here if prompted > "); out.flush()
    if mode == "hang":
        time.sleep(120)
    if mode == "code":
        line = sys.stdin.readline().strip()
        if line != "FAKE-CODE":
            out.write("\\r\\nOAuth error: wrong code\\r\\n"); out.flush(); sys.exit(1)
    if mode == "declined":
        out.write("\\r\\n\\x1b[31mOAuth error: access denied by the user\\x1b[39m\\r\\n"); out.flush(); sys.exit(1)
    if mode == "quiet_exit":
        sys.exit(0)
    after = os.environ.get("FAKE_STATUS_AFTER")
    if after:
        shutil.copyfile(after, os.environ["FAKE_STATUS_FILE"])
    out.write("\\r\\n\\x1b[32mLogin successful.\\x1b[39m Press \\x1b[1mEnter\\x1b[22m to continue\\u2026\\r\\n")
    out.flush()
    if mode == "linger":
        time.sleep(60); sys.exit(0)
    sys.stdin.readline()
    note("got-enter")
    sys.exit(0)
    """
)


@pytest.fixture
def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir()
    path.write_text(FAKE_LOGIN.format(python=sys.executable, url=URL), encoding="utf-8")
    path.chmod(0o755)
    status = tmp_path / "status.json"
    status.write_text(json.dumps(STATUS_OK), encoding="utf-8")
    monkeypatch.setenv("FAKE_STATUS_FILE", str(status))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.log"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-api-key-not-real")
    return path


def _log(fake_claude: Path) -> list[str]:
    path = fake_claude.parent.parent / "claude.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _login_settled(raw: str) -> bool:
    return claude_login.LOGIN_SUCCESS_LINE in si.strip_ansi(raw[-20000:])


# --- the shared terminal runner ------------------------------------------------------


def test_reply_is_sent_once_when_the_marker_shows(fake_claude: Path) -> None:
    events: list[si.SignInEvent] = []
    code, raw = si.run_cli_on_pty(
        [str(fake_claude), "auth", "login", "--claudeai"],
        on_event=events.append,
        settled=_login_settled,
        reply=(claude_login.LOGIN_SUCCESS_LINE, b"\r"),
        timeout=30,
    )
    assert code == 0
    assert _log(fake_claude).count("got-enter") == 1
    assert any(e.kind == "waiting_for_browser" and e.url == URL for e in events)
    assert "Login successful" in si.strip_ansi(raw)


def test_a_quiet_cli_after_success_is_ended(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_LOGIN_MODE", "linger")
    # A short quiet spell, so the run ends in about half a second; the CLI lingers for 60 s, the time limit is
    # 60 s, and the bound sits halfway (dozens of times the run, however loaded the machine).
    monkeypatch.setattr(si, "_SETTLED_SECONDS", 0.3)
    started = time.monotonic()
    code, _raw = si.run_cli_on_pty(
        [str(fake_claude), "auth", "login", "--claudeai"], on_event=lambda _e: None, settled=_login_settled, timeout=60
    )
    assert code == 0
    assert time.monotonic() - started < 30  # ended once quiet, not at the time limit


def test_a_cli_that_never_settles_runs_to_the_time_limit(fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_LOGIN_MODE", "hang")
    code, raw = si.run_cli_on_pty(
        [str(fake_claude), "auth", "login", "--claudeai"], on_event=lambda _e: None, settled=_login_settled, timeout=2
    )
    assert code is None and "Paste code here" in si.strip_ansi(raw)


# --- `log_in` and `scoutctl auth login` ----------------------------------------------

BEFORE_ENDS = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
AFTER_ENDS = datetime(2027, 1, 9, 9, 0, tzinfo=UTC)
LOGIN_NOW = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
FAKE_TOKEN = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"


def _login(
    ends: datetime | None = AFTER_ENDS,
    *,
    org: str | None = "org-fake-a",
    method: str = "claude.ai",
    logged_in: bool = True,
    problem: str | None = None,
) -> claude_auth.LoginState:
    return claude_auth.LoginState(LOGIN_NOW, method, logged_in, ends, "alex@example.com", problem, org_id=org)


SIGNED_OUT = claude_auth.LoginState(LOGIN_NOW, "none", False, None, None, None)
UNKNOWN = claude_auth.LoginState(LOGIN_NOW, "unknown", False, None, None, "status_timeout")


def _reads(*states: claude_auth.LoginState):
    queue = list(states)

    def read(*_a: Any, **_k: Any) -> claude_auth.LoginState:
        return queue.pop(0)

    return read


def _pty(code: int | None = 0, raw: str = "Login successful.", *, raises: BaseException | None = None, seen=None):
    def run(argv: list[str], **kw: Any) -> tuple[int | None, str]:
        if seen is not None:
            seen["argv"] = argv
            seen.update(kw)
        if raises is not None:
            raise raises
        kw["on_event"](si.SignInEvent("waiting_for_browser", url=URL))
        return code, raw

    return run


def _store(home: Path) -> claude_auth.FileTokenStore:
    return claude_auth.FileTokenStore(home / ".config" / "scout" / claude_auth.TOKEN_FILENAME)


def _log_in(home: Path, run_pty, *states: claude_auth.LoginState, events: list | None = None, **kw: Any):
    return claude_login.log_in(
        _store(home),
        claude_bin="claude",
        on_event=(events.append if events is not None else lambda _e: None),
        run_pty=run_pty,
        read_state=_reads(*states),
        now=LOGIN_NOW,
        home=home,
        **kw,
    )


def test_ok_records_and_reports_the_new_end_date(home: Path) -> None:
    events: list[si.SignInEvent] = []
    seen: dict = {}
    result = _log_in(home, _pty(seen=seen), _login(BEFORE_ENDS), _login(AFTER_ENDS), events=events)
    assert result.ok and result.reason == "ok"
    assert result.login is not None and result.login.ends_at == AFTER_ENDS
    assert [e.kind for e in events] == ["started", "waiting_for_browser", "verifying"]
    assert seen["argv"] == ["claude", "auth", "login", "--claudeai", "--email", "alex@example.com"]
    assert seen["reply"] == (claude_login.LOGIN_SUCCESS_LINE, b"\r")
    assert seen["settled"]("x\x1b[32mLogin successful.\x1b[39m Press Enter") is True
    rec = claude_auth.read_login_record(home)
    assert rec is not None and rec.source == "auth-login" and rec.ends_at == AFTER_ENDS
    d = result.to_dict(LOGIN_NOW)
    assert d["schema_version"] == 1 and d["event"] == "done" and d["ok"] is True
    assert d["login"]["ends_at"] == "2027-01-09T09:00:00Z" and d["login"]["days_left"] == 31
    assert d["status"]["login"]["ends_at"] == "2027-01-09T09:00:00Z"
    assert d["account_changed"] is False and d["runs_org_differs"] is None and d["token_stored"] is False
    assert "org-fake" not in json.dumps(d)


def test_a_success_that_did_not_move_the_end_date_is_unchanged(home: Path) -> None:
    # The CLI said "Login successful" but the login reads back as before (it was ended before it saved, or it
    # kept the old login): not "signed in again".
    result = _log_in(home, _pty(), _login(BEFORE_ENDS), _login(BEFORE_ENDS))
    assert not result.ok and result.reason == "unchanged" and result.renewed is False
    assert "nothing changed" in result.message.lower() and "2026-12-12" in result.message
    assert result.to_dict(LOGIN_NOW)["renewed"] is False


def test_renewed_says_whether_the_login_moved(home: Path) -> None:
    ok = _log_in(home, _pty(), _login(BEFORE_ENDS), _login(AFTER_ENDS))
    assert ok.ok and ok.renewed is True and ok.to_dict(LOGIN_NOW)["renewed"] is True
    # Cancelled after the browser step finished: the login moved anyway, and the app says so.
    late = _log_in(home, _pty(raises=si.Cancelled()), _login(BEFORE_ENDS), _login(AFTER_ENDS))
    assert late.reason == "cancelled" and late.renewed is True
    # Signed out before: a claude.ai login now is a renewal.
    fresh = _log_in(home, _pty(), SIGNED_OUT, _login(AFTER_ENDS))
    assert fresh.ok and fresh.renewed is True
    # Nothing to compare: a confirmed sign-in stays ok, and renewed is unknown.
    assert _log_in(home, _pty(), UNKNOWN, _login(AFTER_ENDS)).renewed is None
    blind = _log_in(home, _pty(), _login(None), _login(None))
    assert blind.ok and blind.renewed is None
    # Signed out afterwards, or the same login: not renewed.
    assert _log_in(home, _pty(1, "OAuth error"), _login(BEFORE_ENDS), SIGNED_OUT).renewed is False
    assert _log_in(home, _pty(1, "OAuth error"), _login(BEFORE_ENDS), _login(BEFORE_ENDS)).renewed is False


def _pty_calls(*answers: tuple[int | None, str], calls: list[list[str]]):
    queue = list(answers)

    def run(argv: list[str], **kw: Any) -> tuple[int | None, str]:
        calls.append(argv)
        return queue.pop(0)

    return run


def test_a_claude_without_email_is_retried_without_it(home: Path) -> None:
    calls: list[list[str]] = []
    run = _pty_calls((1, "error: unknown option '--email'\r\n"), (0, "Login successful."), calls=calls)
    result = _log_in(home, run, _login(BEFORE_ENDS), _login(AFTER_ENDS))
    assert result.ok
    assert calls == [
        ["claude", "auth", "login", "--claudeai", "--email", "alex@example.com"],
        ["claude", "auth", "login", "--claudeai"],
    ]


@pytest.mark.parametrize(
    ("before", "raw"),
    [
        (_login(BEFORE_ENDS), "OAuth error: access denied"),  # another failure
        (_login(BEFORE_ENDS), "error: unknown option '--claudeai'"),  # another option
        (UNKNOWN, "error: unknown option '--email'"),  # no --email was passed
    ],
)
def test_other_failures_are_not_retried(home: Path, before: claude_auth.LoginState, raw: str) -> None:
    calls: list[list[str]] = []
    result = _log_in(home, _pty_calls((1, raw), calls=calls), before, _login(BEFORE_ENDS))
    assert result.reason == "cli_failed" and len(calls) == 1


def test_email_is_passed_only_when_known() -> None:
    assert claude_login.login_argv("claude", None) == ["claude", "auth", "login", "--claudeai"]
    assert claude_login.login_argv("claude", "a@example.com")[-2:] == ["--email", "a@example.com"]


def test_no_email_when_the_login_was_unreadable(home: Path) -> None:
    seen: dict = {}
    _log_in(home, _pty(seen=seen), UNKNOWN, _login())
    assert "--email" not in seen["argv"]


def test_account_changed(home: Path) -> None:
    changed = _log_in(home, _pty(), _login(BEFORE_ENDS, org="org-fake-a"), _login(org="org-fake-b"))
    assert changed.ok and changed.account_changed is True
    unknown = _log_in(home, _pty(), _login(BEFORE_ENDS, org=None), _login(org="org-fake-b"))
    assert unknown.account_changed is False


def test_runs_org_differs_uses_the_provider(home: Path) -> None:
    differs = _log_in(home, _pty(), _login(BEFORE_ENDS), _login(org="org-fake-b"), pinned_org=lambda: "org-fake-a")
    assert differs.runs_org_differs is True
    same = _log_in(home, _pty(), _login(BEFORE_ENDS), _login(org="org-fake-a"), pinned_org=lambda: "org-fake-a")
    assert same.runs_org_differs is False
    assert _log_in(home, _pty(), _login(BEFORE_ENDS), _login()).runs_org_differs is None


def test_cli_failed_rereads_and_reports_signed_out(home: Path) -> None:
    raw = "Paste code here if prompted > \r\n\x1b[31mOAuth error: access denied by the user\x1b[39m\r\n"
    result = _log_in(home, _pty(1, raw), _login(BEFORE_ENDS), SIGNED_OUT)
    assert not result.ok and result.reason == "cli_failed"
    assert result.login is SIGNED_OUT and "access denied" in result.message
    rec = claude_auth.read_login_record(home)
    assert rec is not None and rec.method == "none" and rec.source == "auth-login"


def test_cli_failed_keeps_a_login_still_in_place(home: Path) -> None:
    result = _log_in(home, _pty(1, "OAuth error: timeout"), _login(BEFORE_ENDS), _login(BEFORE_ENDS))
    assert result.reason == "cli_failed" and result.login is not None and result.login.ends_at == BEFORE_ENDS


def test_a_cli_that_exits_0_without_success_failed(home: Path) -> None:
    result = _log_in(home, _pty(0, "Paste code here if prompted > "), _login(BEFORE_ENDS), _login(BEFORE_ENDS))
    assert result.reason == "cli_failed"


@pytest.mark.parametrize(
    ("after", "reason"),
    [
        (SIGNED_OUT, "not_signed_in"),
        (claude_auth.LoginState(LOGIN_NOW, "oauth_token", True, None, None, None), "not_signed_in"),
        (UNKNOWN, "status_failed"),
        # A method a newer Claude Code names differently is "couldn't confirm", not "signed out".
        (claude_auth.LoginState(LOGIN_NOW, "claude.ai-v2", True, ENDS, None, None), "status_failed"),
    ],
)
def test_a_success_the_status_does_not_confirm(home: Path, after: claude_auth.LoginState, reason: str) -> None:
    result = _log_in(home, _pty(), _login(BEFORE_ENDS), after)
    assert not result.ok and result.reason == reason and result.login is after


def test_status_failed_writes_no_record(home: Path) -> None:
    _log_in(home, _pty(), _login(BEFORE_ENDS), UNKNOWN)
    assert claude_auth.read_login_record(home) is None


def test_timed_out_rereads(home: Path) -> None:
    result = _log_in(home, _pty(None, ""), _login(BEFORE_ENDS), _login(BEFORE_ENDS), timeout=600)
    assert result.reason == "timed_out" and "10 minutes" in result.message
    assert result.login is not None and result.login.ends_at == BEFORE_ENDS


def test_cancelled_rereads(home: Path) -> None:
    result = _log_in(home, _pty(raises=si.Cancelled()), _login(BEFORE_ENDS), _login(BEFORE_ENDS))
    assert result.reason == "cancelled" and result.login is not None and result.login.ends_at == BEFORE_ENDS


def test_cli_stuck(home: Path) -> None:
    result = _log_in(home, _pty(raises=si.CliStuck()), _login(BEFORE_ENDS), _login(BEFORE_ENDS))
    assert result.reason == "cli_stuck"


def test_no_claude_does_not_reread(home: Path) -> None:
    result = _log_in(home, _pty(raises=FileNotFoundError(2, "No such file or directory")), UNKNOWN)
    assert result.reason == "no_claude" and "No such file" in result.message


def test_a_stored_token_is_untouched(home: Path) -> None:
    store = _store(home)
    claude_auth.save_token(store, FAKE_TOKEN, now=LOGIN_NOW)
    result = _log_in(home, _pty(), _login(BEFORE_ENDS), _login())
    assert result.ok and store.read() == FAKE_TOKEN
    d = result.to_dict(LOGIN_NOW)
    assert d["token_stored"] is True and FAKE_TOKEN not in json.dumps(d)


def test_refused_login(home: Path) -> None:
    result = claude_login.refused_login(_store(home), si.LockRefusal("busy", si.BUSY_MESSAGE), now=LOGIN_NOW)
    assert result.reason == "busy" and result.login is None and result.to_dict(LOGIN_NOW)["login"] is None


# --- the command ---------------------------------------------------------------------


@pytest.fixture
def _linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")


@pytest.mark.usefixtures("_linux")
def test_busy(home: Path, fake_claude: Path) -> None:
    with si.sign_in_lock(si.lock_path(claude_auth.default_store())) as refusal:
        assert refusal is None
        res = runner.invoke(app, ["auth", "login", "--json", "--claude-bin", str(fake_claude)], input="")
    assert res.exit_code == 1
    lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
    assert len(lines) == 1 and lines[0]["event"] == "done" and lines[0]["reason"] == "busy"
    assert not any("auth', 'login" in line for line in _log(fake_claude))


@pytest.mark.usefixtures("_linux")
def test_cli_end_to_end_with_a_fake_claude(home: Path, fake_claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    after = fake_claude.parent.parent / "after.json"
    after.write_text(
        json.dumps(dict(STATUS_OK, loginExpiresAt="2027-01-09T09:00:00.000Z", orgId="org-fake-b")), encoding="utf-8"
    )
    monkeypatch.setenv("FAKE_STATUS_AFTER", str(after))
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", FAKE_TOKEN)
    res = runner.invoke(app, ["auth", "login", "--json", "--claude-bin", str(fake_claude)], input="")
    assert res.exit_code == 0, res.stdout
    lines = [json.loads(line) for line in res.stdout.strip().splitlines()]
    assert [line["event"] for line in lines][:2] == ["started", "waiting_for_browser"]
    assert lines[-2]["event"] == "verifying"
    done = lines[-1]
    assert done["ok"] is True and done["login"]["ends_at"] == "2027-01-09T09:00:00Z"
    assert done["account_changed"] is True
    assert "org-fake" not in res.stdout and FAKE_TOKEN not in res.stdout
    log = _log(fake_claude)
    assert log.count("got-enter") == 1
    assert all("token=-" in line and "api_key=False" in line for line in log if line.startswith("["))
    assert any("'--email', 'alex@example.com'" in line for line in log)


@pytest.mark.usefixtures("_linux")
@pytest.mark.parametrize("command", ["login", "sign-in"])
def test_a_scheduled_run_cannot_sign_in(
    home: Path, fake_claude: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # A run must never open a browser sign-in or replace the owner's login or token.
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "this command runs inside a scheduled run")
    res = runner.invoke(app, ["auth", command, "--json", "--claude-bin", str(fake_claude)], input="")
    assert res.exit_code == 4 and "refused" in res.output
    assert _log(fake_claude) == []
    assert claude_auth.read_login_record(home) is None


@pytest.mark.usefixtures("_linux")
def test_cli_text_mode_needs_a_terminal(home: Path, fake_claude: Path) -> None:
    res = runner.invoke(app, ["auth", "login", "--claude-bin", str(fake_claude)], input="")
    assert res.exit_code == 2 and "needs a terminal or --json" in res.output
