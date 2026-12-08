"""`scoutctl auth status | sign-in | verify | clear --json` are a contract with the Mac app (#894).

The app's "Claude sign-in for scheduled runs" card, its setup step and the recovery buttons read
them. ``tests/fixtures/contract/claude-auth.json`` is the canonical copy: one example of each
document, keyed by name. The app keeps a byte copy at
``apps/macos/ScoutTests/Fixtures/claude-auth.json`` (``contract.yml`` compares them). Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite the canonical file from the builder below, then ``cp`` it
over the app copy and update the pins in ``apps/macos/ScoutTests/Engine/ClaudeSignInTests.swift``.

The store is the Keychain backend behind the conftest's fake ``security`` (its location text is
the same on every machine), for the account ``alex``. No document carries a token: the builder
uses an obviously fake one and the test checks it never appears. A new field or state goes into
the builder, never the JSON.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scout import claude_auth
from scout import claude_sign_in as si

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "claude-auth.json"

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"
URL = "https://claude.ai/oauth/authorize?code=true&client_id=fake-client&state=fake-state"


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
    return docs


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
