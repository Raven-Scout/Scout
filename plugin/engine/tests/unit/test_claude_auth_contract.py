"""`scoutctl auth status | sign-in | login | verify | clear --json` are a contract with the Mac app (#894).

The app's "Claude sign-in for scheduled runs" card, its setup step and the recovery buttons read
them. ``tests/fixtures/contract/claude-auth.json`` is the canonical copy: one example of each
document, keyed by name. The app keeps a byte copy at
``apps/macos/ScoutTests/Fixtures/claude-auth.json`` (``contract.yml`` compares them). Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite the canonical file from the builder below, then ``cp`` it
over the app copy and update the pins in ``apps/macos/ScoutTests/Engine/ClaudeSignInTests.swift``.

The store is the Keychain backend behind the conftest's fake ``security`` (its location text is
the same on every machine), for the account ``alex``. No document carries a token: the builder
uses an obviously fake one and the test checks it never appears. The Claude login (``login``, from
``claude auth status``) is a fixed made-up one, and no document may carry its organization id. A new
field or state goes into the builder, never the JSON.
"""

from __future__ import annotations

import dataclasses
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout import claude_auth, claude_login
from scout import claude_sign_in as si

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "claude-auth.json"

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"
URL = "https://claude.ai/oauth/authorize?code=true&client_id=fake-client&state=fake-state"
LOGIN_ENDS = datetime(2026, 12, 12, 9, 0, tzinfo=UTC)
RENEWED_ENDS = datetime(2027, 1, 9, 9, 0, tzinfo=UTC)


def _login(ends: datetime | None = LOGIN_ENDS, org: str | None = "org-fake-a") -> claude_auth.LoginState:
    return claude_auth.LoginState(NOW, "claude.ai", True, ends, "alex@example.com", None, org_id=org)


SIGNED_OUT = claude_auth.LoginState(NOW, "none", False, None, None, None)
UNKNOWN = claude_auth.LoginState(NOW, "unknown", False, None, None, "status_timeout")


def _store(tmp_path: Path) -> claude_auth.KeychainTokenStore:
    return claude_auth.KeychainTokenStore(tmp_path / "config", account="alex")


def build(tmp_path: Path) -> dict:
    store = _store(tmp_path)
    docs: dict = {"status_login": claude_auth.status(store, now=NOW).to_dict()}
    # The login's check runs with no MCP servers, so it counts no claude.ai connectors: null.
    login_ok = si.VerifyResult(True, "ok", "Claude answered a test question with this sign-in.")
    docs["verify_login_ok"] = si.verify_document(claude_auth.status(store, now=NOW), login_ok)

    claude_auth.save_token(store, FAKE, now=NOW - timedelta(days=10))
    token_status = claude_auth.status(store, now=NOW)
    docs["status_token"] = token_status.to_dict()
    claude_auth.save_token(store, FAKE, now=NOW - timedelta(days=345))
    docs["status_expiring"] = claude_auth.status(store, now=NOW).to_dict()
    claude_auth.clear_token(store)

    events: list[si.SignInEvent] = []

    def setup(_claude: str, *, on_event, code_fd, timeout) -> tuple[int | None, str]:
        on_event(si.SignInEvent("waiting_for_browser"))
        on_event(si.SignInEvent("waiting_for_browser", url=URL))
        on_event(si.SignInEvent("code_prompt"))
        return 0, f"Long-lived authentication token created\r\nYour OAuth token (valid for 1 year):\r\n{FAKE}\r\n"

    # A token's check counts the claude.ai connectors it is offered: none.
    ok = si.VerifyResult(
        True, "ok", "Claude answered a test question with this sign-in.", si.ClaudeAIConnectors(servers=0, tools=0)
    )
    rejected = si.VerifyResult(False, "rejected", "Invalid authentication credentials")
    result = si.sign_in(
        store, claude_bin="claude", on_event=events.append, setup=setup, verify=lambda *_a, **_k: ok, now=NOW
    )
    docs["sign_in_events"] = [e.to_dict() for e in events]
    docs["sign_in_ok"] = result.to_dict()
    docs["verify_ok"] = si.verify_document(claude_auth.status(store, now=NOW), ok)
    docs["verify_rejected"] = si.verify_document(claude_auth.status(store, now=NOW), rejected)
    docs["sign_in_rejected"] = si.sign_in(
        store,
        claude_bin="claude",
        on_event=lambda _e: None,
        setup=setup,
        verify=lambda *_a, **_k: rejected,
        now=NOW,
    ).to_dict()

    def cancelled(*_a, **_k) -> tuple[int | None, str]:
        raise si.Cancelled

    docs["sign_in_cancelled"] = si.sign_in(
        store, claude_bin="claude", on_event=lambda _e: None, setup=cancelled, now=NOW
    ).to_dict()
    offline = si.VerifyResult(False, "network", "Error: connect ECONNREFUSED 127.0.0.1:443")
    docs["sign_in_offline"] = si.sign_in(
        store, claude_bin="claude", on_event=lambda _e: None, setup=setup, verify=lambda *_a, **_k: offline, now=NOW
    ).to_dict()
    docs["sign_in_busy"] = si.refused_result(store, si.LockRefusal("busy", si.BUSY_MESSAGE), now=NOW).to_dict()
    docs["clear_busy"] = si.clear_document(
        False, claude_auth.status(store, now=NOW), error=si.CLEAR_BUSY_MESSAGE, busy=True
    )

    def stuck(*_a, **_k) -> tuple[int | None, str]:
        raise si.CliStuck

    docs["sign_in_stuck"] = si.sign_in(
        store, claude_bin="claude", on_event=lambda _e: None, setup=stuck, now=NOW
    ).to_dict()
    # A fixed, made-up path: the real one is the account's ~/.config/scout.
    unsafe = si.unsafe_lock_refusal(Path("/home/someone/.config/scout") / si.LOCK_FILENAME, "a symlink")
    docs["sign_in_lock_failed"] = si.refused_result(store, unsafe, now=NOW).to_dict()
    docs["clear_lock_failed"] = si.clear_document(
        False, claude_auth.status(store, now=NOW), error=unsafe.message, lock_failed=True
    )
    removed = claude_auth.clear_token(store)
    docs["clear"] = si.clear_document(removed, claude_auth.status(store, now=NOW))
    docs["status_login_after_clear"] = claude_auth.status(store, now=NOW).to_dict()
    _login_docs(tmp_path, store, docs)
    return docs


def _login_docs(tmp_path: Path, store: claude_auth.KeychainTokenStore, docs: dict) -> None:
    """``auth status --json`` with the login block, and ``auth login --json``'s lines."""

    def status_with(login: claude_auth.LoginState) -> dict:
        return dataclasses.replace(claude_auth.status(store, now=NOW), login=login).to_dict()

    docs["status_with_login"] = status_with(_login())
    docs["status_login_unknown"] = status_with(UNKNOWN)
    docs["status_signed_out"] = status_with(SIGNED_OUT)

    def log_in(
        *states: claude_auth.LoginState, code: int | BaseException | None = 0, raw: str = "Login successful.", **kw
    ) -> dict:
        queue = list(states)

        def pty(_argv: list[str], *, on_event, **_k) -> tuple[int | None, str]:
            if isinstance(code, BaseException):
                raise code
            on_event(si.SignInEvent("waiting_for_browser"))
            on_event(si.SignInEvent("waiting_for_browser", url=URL))
            on_event(si.SignInEvent("code_prompt"))
            return code, raw

        return claude_login.log_in(
            store,
            claude_bin="claude",
            on_event=kw.pop("on_event", lambda _e: None),
            run_pty=pty,
            read_state=lambda *_a, **_k: queue.pop(0),
            now=NOW,
            home=tmp_path / "home",
            **kw,
        ).to_dict(NOW)

    events: list[si.SignInEvent] = []
    docs["login_ok"] = log_in(_login(), _login(RENEWED_ENDS), on_event=events.append)
    docs["login_events"] = [e.to_dict() for e in events]
    docs["login_account_changed"] = log_in(_login(), _login(RENEWED_ENDS, org="org-fake-b"))
    claude_auth.save_token(store, FAKE, now=NOW - timedelta(days=10))
    docs["login_token_stored"] = log_in(_login(), _login(RENEWED_ENDS))
    claude_auth.clear_token(store)
    docs["login_cancelled"] = log_in(_login(), _login(), code=si.Cancelled())
    docs["login_cli_failed"] = log_in(
        _login(), SIGNED_OUT, code=1, raw="\x1b[31mOAuth error: access denied by the user\x1b[39m\r\n"
    )
    docs["login_not_signed_in"] = log_in(_login(), SIGNED_OUT)
    # "Login successful", but the login ends as before; and a sign-in stopped after the browser step renewed it.
    docs["login_unchanged"] = log_in(_login(), _login())
    docs["login_cancelled_renewed"] = log_in(_login(), _login(RENEWED_ENDS), code=si.Cancelled())
    docs["login_busy"] = claude_login.refused_login(store, si.LockRefusal("busy", si.BUSY_MESSAGE), now=NOW).to_dict(
        NOW
    )


def render(docs: dict) -> str:
    return json.dumps(docs, indent=2, sort_keys=True) + "\n"


def test_contract_fixture_matches(tmp_path: Path) -> None:
    text = render(build(tmp_path))
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, (
        "claude-auth.json drifted: SCOUT_REGEN_CONTRACT=1 to regenerate, then cp it to the app"
    )


def test_no_document_carries_the_token(tmp_path: Path) -> None:
    text = render(build(tmp_path))
    assert FAKE not in text and "sk-ant-" not in text


def test_every_document_is_versioned(tmp_path: Path) -> None:
    docs = build(tmp_path)
    for name, doc in docs.items():
        items = doc if isinstance(doc, list) else [doc]
        for d in items:
            assert d["schema_version"] == 1, name
            if "status" in d:
                assert d["status"]["schema_version"] == claude_auth.STATUS_SCHEMA_VERSION, name


def test_the_shapes_the_app_relies_on(tmp_path: Path) -> None:
    docs = build(tmp_path)
    assert docs["status_login"]["mode"] == "login" and docs["status_login"]["expires_at"] is None
    assert docs["status_token"]["days_left"] == 355 and docs["status_token"]["expiring"] is False
    assert docs["status_expiring"]["days_left"] == 20 and docs["status_expiring"]["expiring"] is True
    assert [e["event"] for e in docs["sign_in_events"]] == [
        "started",
        "waiting_for_browser",
        "waiting_for_browser",
        "code_prompt",
        "verifying",
    ]
    assert docs["sign_in_ok"]["ok"] is True and docs["sign_in_ok"]["status"]["mode"] == "token"
    none = {"loaded": False, "servers": 0, "tools": 0}
    assert docs["sign_in_ok"]["verify"]["claude_ai_connectors"] == none
    assert docs["verify_ok"]["claude_ai_connectors"] == none
    assert docs["verify_login_ok"]["claude_ai_connectors"] is None and docs["verify_login_ok"]["mode"] == "login"
    assert docs["verify_rejected"]["claude_ai_connectors"] is None
    assert docs["sign_in_rejected"]["reason"] == "verify_rejected"
    assert docs["sign_in_rejected"]["status"]["mode"] == "token"  # the earlier token stays
    assert docs["sign_in_cancelled"]["reason"] == "cancelled"
    assert (
        docs["sign_in_offline"]["reason"] == "verify_failed"
        and docs["sign_in_offline"]["verify"]["reason"] == "network"
    )
    assert docs["sign_in_busy"]["reason"] == "busy" and docs["sign_in_busy"]["ok"] is False
    assert docs["clear_busy"]["busy"] is True and docs["clear_busy"]["removed"] is False
    assert docs["sign_in_stuck"]["reason"] == "cli_stuck" and docs["sign_in_stuck"]["ok"] is False
    assert docs["sign_in_lock_failed"]["reason"] == "lock_failed"
    assert si.LOCK_FILENAME in docs["sign_in_lock_failed"]["message"]
    assert docs["clear_lock_failed"]["lock_failed"] is True and docs["clear_lock_failed"]["removed"] is False
    assert si.LOCK_FILENAME in docs["clear_lock_failed"]["error"]
    assert docs["clear"]["removed"] is True and docs["clear"]["status"]["mode"] == "login"
    assert docs["status_login"]["login"] is None  # only `auth status` reads the login
    assert docs["status_with_login"]["login"]["days_left"] == 5
    assert docs["status_with_login"]["login"]["email"] == "alex@example.com"
    assert docs["status_login_unknown"]["login"]["method"] == "unknown"
    assert docs["status_signed_out"]["login"]["logged_in"] is False
    assert [e["event"] for e in docs["login_events"]] == [
        "started",
        "waiting_for_browser",
        "waiting_for_browser",
        "code_prompt",
        "verifying",
    ]
    assert docs["login_ok"]["ok"] is True and docs["login_ok"]["login"]["ends_at"] == "2027-01-09T09:00:00Z"
    assert docs["login_ok"]["token_stored"] is False and docs["login_ok"]["runs_org_differs"] is None
    assert docs["login_account_changed"]["account_changed"] is True
    assert docs["login_token_stored"]["token_stored"] is True and docs["login_token_stored"]["ok"] is True
    assert docs["login_cancelled"]["reason"] == "cancelled" and docs["login_cancelled"]["login"] is not None
    assert docs["login_cli_failed"]["reason"] == "cli_failed"
    assert docs["login_cli_failed"]["login"]["logged_in"] is False
    assert docs["login_not_signed_in"]["reason"] == "not_signed_in"
    assert docs["login_ok"]["renewed"] is True and docs["login_cancelled"]["renewed"] is False
    assert docs["login_unchanged"]["ok"] is False and docs["login_unchanged"]["reason"] == "unchanged"
    assert docs["login_unchanged"]["renewed"] is False
    assert (
        docs["login_cancelled_renewed"]["reason"] == "cancelled" and docs["login_cancelled_renewed"]["renewed"] is True
    )
    assert docs["login_busy"]["reason"] == "busy" and docs["login_busy"]["login"] is None
    assert "org-fake" not in render(docs)
