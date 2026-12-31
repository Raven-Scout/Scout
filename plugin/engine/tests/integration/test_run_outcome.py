"""templates/scripts/run-outcome.sh — the out-of-band record of how each run ended.

Every runner calls ``scripts/run-outcome.sh record <mode> <exit> <start> <log>``
after the session. The script appends a row to ``.scout-logs/run-outcomes.jsonl``,
names the failure class from the run's log, then calls ``scoutctl health notify
--quiet`` after every run. If scoutctl cannot run, it raises one local desktop
alert a day (the floor). It lives in the runner, not the session, because the
failure it watches for is a run that dies before the session can report anything.

The template is rendered into a temporary vault and run by the real shell, with
a stand-in ``scoutctl`` that records each call.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import run_failure, run_resume
from scout.kb import hook_paths
from scout.scripts.phase_assembly import render_template
from tests._run_failure import PY_STATE_DIR

TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "scripts" / "run-outcome.sh.tmpl"

# A ceiling for a hang, not a speed check: the script takes about 0.2 s, but a loaded macOS runner in the
# parallel suite has run tests 20x slower than a dev Mac.
RUN_TIMEOUT_S = 120

# The sign-in race, as a synthetic line: the CLI's real one names the account's email.
AUTH_RACE_LINE = (
    "Claude Code couldn't verify your sign-in with Anthropic yet (its sign-in token was still being "
    "refreshed, often by another Claude Code process), so it couldn't load your organization's settings "
    "for alex@example.com."
)

ORG_SETTINGS_LINE = (
    "Claude Code is still loading your organization's settings. Acme Co requires them before a session can "
    "start; this usually takes a few seconds."
)

# A working one (exit_code 0) names a run's failure class with this checkout's engine (#937); that call isn't recorded.
SCOUTCTL_STUB = """#!/usr/bin/env python3
import json, os, sys
@STATE@if {exit_code} == 0 and sys.argv[1:2] == ["run-failure"]:
    os.execv(@PYTHON@, [@PYTHON@, "-m", "scout.cli", *sys.argv[1:]])
with open({calls!r}, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit({exit_code})
""".replace("@PYTHON@", repr(sys.executable)).replace("@STATE@", PY_STATE_DIR)


def _script(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    return v


def _install(vault: Path, *, scoutctl: Path) -> Path:
    text = render_template(
        TEMPLATE.read_text(encoding="utf-8"),
        {"SCOUT_DIR": str(vault), "SCOUTCTL_BIN": str(scoutctl), "INSTANCE_NAME": "Scout"},
    )
    assert "{{" not in text
    return _script(vault / "scripts" / "run-outcome.sh", text)


@pytest.fixture
def calls(vault: Path) -> Path:
    return vault / "scoutctl.calls"


@pytest.fixture
def outcome(vault: Path, calls: Path) -> Path:
    stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_STUB.format(calls=str(calls), exit_code=0))
    return _install(vault, scoutctl=stub)


def _log(vault: Path, text: str, name: str = "scout-2026-01-05_08-00.log") -> Path:
    path = vault / ".scout-logs" / name
    path.write_text(text, encoding="utf-8")
    return path


def _record(
    script: Path, mode: str, exit_code: int, log: Path, *extra: str, **env: str
) -> subprocess.CompletedProcess[str]:
    started = str(int(time.time()) - 90)
    return subprocess.run(
        ["bash", str(script), "record", mode, str(exit_code), started, str(log), *extra],
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
    )


def _ledger(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "run-outcomes.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _notices(calls: Path) -> list[list[str]]:
    if not calls.exists():
        return []
    return [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]


def _notifier_bin(tmp_path: Path) -> tuple[Path, Path]:
    """Fake `osascript` + `notify-send` that append their argv to a record file.

    Every test that can reach the floor puts these first on PATH, so none ever
    pops a real desktop notification.
    """
    fake_bin = tmp_path / "fakebin"
    fake_bin.mkdir()
    record = tmp_path / "notifications.log"
    for name in ("osascript", "notify-send"):
        p = fake_bin / name
        p.write_text(f'#!/bin/bash\necho "{name} $*" >> "{record}"\ncat > /dev/null\n', encoding="utf-8")
        p.chmod(0o755)
    return fake_bin, record


def _notifications(record: Path) -> list[str]:
    return record.read_text(encoding="utf-8").splitlines() if record.exists() else []


@pytest.fixture
def notifier(tmp_path: Path) -> tuple[Path, Path]:
    return _notifier_bin(tmp_path)


def _env(fake_bin: Path, **env: str) -> dict[str, str]:
    return {"PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}", **env}


def _path_without_scoutctl(fake_bin: Path) -> str:
    """The suite's own PATH behind the fake notifiers, minus every folder that holds a ``scoutctl``.

    So the script finds no scoutctl to fall back on, and still runs the ``python3`` and ``git`` every other test
    here runs. Not ``/usr/bin:/bin``: on macOS those two are the Command Line Tools' shims, which go through
    xcrun, and with them a record ran past its 30 s timeout on a loaded CI runner (2026-12-14).
    """
    dirs = [d for d in os.environ["PATH"].split(os.pathsep) if d and not (Path(d) / "scoutctl").exists()]
    return os.pathsep.join([str(fake_bin), *dirs])


# ---------- the ledger ----------


def test_a_successful_run_is_recorded_and_sends_nothing(
    vault: Path, outcome: Path, calls: Path, notifier: tuple[Path, Path]
) -> None:
    log = _log(vault, "=== Scout run finished (exit code: 0) ===\n")

    result = _record(outcome, "morning-briefing", 0, log, **_env(notifier[0]))

    assert result.returncode == 0, result.stderr
    (row,) = _ledger(vault)
    assert row["mode"] == "morning-briefing"
    assert row["slot"] == "morning-briefing"
    assert row["exit_code"] == 0
    assert row["failure_class"] == "ok"
    assert row["log"] == log.name
    assert row["finished_at"] >= row["started_at"]
    assert 85 <= row["duration_s"] <= 120
    assert not any(argv[:1] == ["notify"] for argv in _notices(calls))
    assert _notifications(notifier[1]) == []


def test_the_slot_is_the_dispatcher_slot_when_one_is_set(vault: Path, outcome: Path) -> None:
    log = _log(vault, "")

    _record(outcome, "manual", 0, log, SCOUT_FORCE_MODE="evening-consolidation")

    (row,) = _ledger(vault)
    assert (row["slot"], row["mode"]) == ("evening-consolidation", "manual")


@pytest.mark.parametrize("model", ["sonnet", "qwen3:8b", "gpt_oss-20b"])
def test_the_row_records_the_model_the_runner_used(vault: Path, outcome: Path, model: str) -> None:
    from scout import health

    _record(outcome, "midday-consolidation", 0, _log(vault, ""), SCOUT_MODEL=model)

    (row,) = _ledger(vault)
    assert row["model"] == model
    assert health.read_outcomes(vault)[0].model == model


def _this_run_files(vault: Path, *, sign_in: dict | None, offer: dict | None) -> None:
    logs = vault / ".scout-logs"
    if sign_in is not None:
        (logs / ".claude-sign-in.json").write_text(json.dumps(sign_in), encoding="utf-8")
    if offer is not None:
        (logs / "claude-ai-offer.json").write_text(json.dumps(offer), encoding="utf-8")


RUN_LOG = "scout-2026-01-05_08-00.log"  # _log's default name: the run being recorded


def _offer(
    tools: object, *, at: str | None = None, measured: object = True, servers: object = 0, run_log: str = RUN_LOG
) -> dict:
    """The Stop hook's file with one run's entry, kept under that run's log name."""
    stamp = at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    entry = {
        "session_id": "s",
        "mode": "m",
        "at": stamp,
        "measured": measured,
        "claude_ai_tools": tools,
        "claude_ai_servers": servers,
    }
    return {"schema_version": 1, "runs": {run_log: entry}}


@pytest.mark.parametrize(
    ("source", "sign_in"),
    [("keychain", "token"), ("file", "token"), ("environment", "environment"), ("login", "login")],
)
def test_the_row_records_how_the_run_signed_in_and_its_claude_ai_tools(
    vault: Path, outcome: Path, source: str, sign_in: str
) -> None:
    """Spec 2026-12-08 §7: the wrapper's sign-in and the Stop hook's count, written this run, reach the row."""
    now = int(time.time())
    _this_run_files(vault, sign_in={"at": now, "source": source, "token_unreadable": False}, offer=_offer(0))
    _record(outcome, "morning-briefing", 0, _log(vault, ""))
    (row,) = _ledger(vault)
    assert (row["sign_in"], row["claude_ai_tools"], row["claude_ai_servers"]) == (sign_in, 0, 0)
    assert "sign_in_reason" not in row


def test_the_row_records_the_wrappers_reason_when_it_names_one(vault: Path, outcome: Path) -> None:
    now = int(time.time())
    good = {"at": now, "source": "keychain", "login_fallback_reason": "login_expired"}
    _this_run_files(vault, sign_in=good, offer=_offer(335, servers=4))
    _record(outcome, "morning-briefing", 0, _log(vault, ""))
    _this_run_files(vault, sign_in={**good, "login_fallback_reason": "Not A Code"}, offer=None)
    _record(outcome, "morning-briefing", 0, _log(vault, ""))
    first, second = _ledger(vault)
    assert (first["sign_in_reason"], first["claude_ai_tools"], first["claude_ai_servers"]) == ("login_expired", 335, 4)
    assert second["sign_in"] == "token" and "sign_in_reason" not in second


@pytest.mark.parametrize(
    ("sign_in", "offer"),
    [
        (None, None),  # neither file
        ({"at": 1_000_000_000, "source": "keychain"}, _offer(0, at="2001-09-09T01:46:40Z")),  # an earlier run's
        ({"at": "now", "source": "keychain"}, _offer("0")),  # not numbers
        ({"at": True, "source": "carrier-pigeon"}, _offer(0, measured=False)),  # odd source, unmeasured
        ({"source": "keychain"}, _offer(-1)),
        ([], _offer(0, at="not a time")),
        (None, _offer(0, run_log="respond-2026-01-05_08-01.log")),  # another run's count: never this run's
        (None, _offer(0, servers="2")),
        (None, {"schema_version": 1, "runs": ["not", "a", "map"]}),
        (None, {"schema_version": 2, "runs": {}}),
    ],
)
def test_sign_in_and_tools_are_left_out_unless_this_run_wrote_them(
    vault: Path, outcome: Path, sign_in: object, offer: dict | None
) -> None:
    logs = vault / ".scout-logs"
    if sign_in is not None:
        (logs / ".claude-sign-in.json").write_text(json.dumps(sign_in), encoding="utf-8")
    if offer is not None:
        (logs / "claude-ai-offer.json").write_text(json.dumps(offer), encoding="utf-8")
    _record(outcome, "morning-briefing", 0, _log(vault, ""))
    (row,) = _ledger(vault)
    assert not {"sign_in", "sign_in_reason", "claude_ai_tools", "claude_ai_servers"} & set(row)


def test_the_row_records_awake_length_and_agent_runtime(vault: Path, outcome: Path) -> None:
    """Spec 2026-11-13 §8.2, §8.6: the runner's awake length and runtime reach the row; junk never does."""
    _record(
        outcome, "dreaming-nightly", 0, _log(vault, ""), SCOUT_RUN_AWAKE_S="2712", SCOUT_AGENT_RUNTIME="claude-code"
    )
    _record(outcome, "dreaming-nightly", 0, _log(vault, ""), SCOUT_RUN_AWAKE_S="12 x", SCOUT_AGENT_RUNTIME='a", "b')
    first, second = _ledger(vault)
    assert (first["awake_s"], first["agent_runtime"]) == (2712, "claude-code")
    assert "awake_s" not in second and "agent_runtime" not in second


def test_a_run_stopped_at_its_timeout_is_class_timeout(vault: Path, outcome: Path) -> None:
    banner = "=== Scout run timeout: Dummy CLI ran past 45 min of awake time (budget.per_runtime) — stopping it ===\n"
    _record(outcome, "dreaming-nightly", 124, _log(vault, "working\n" + banner))
    _record(outcome, "dreaming-nightly", 124, _log(vault, "some other exit 124\n"))
    _record(outcome, "dreaming-nightly", 1, _log(vault, banner))
    assert [r["failure_class"] for r in _ledger(vault)] == ["timeout", "unknown", "unknown"]


def test_the_row_records_which_brain_the_run_was_given(vault: Path, outcome: Path) -> None:
    """#930: the stamp scout_prepare_session exported; anything not in its shape is left out."""
    sha = "ab" * 32
    good = {"SCOUT_BRAIN_SHA256": sha, "SCOUT_BRAIN_BYTES": "189996", "SCOUT_PLUGIN_VERSION": "0.18.39-rc.1"}
    _record(outcome, "morning-briefing", 0, _log(vault, ""), **good)
    _record(outcome, "morning-briefing", 0, _log(vault, ""), **{**good, "SCOUT_BRAIN_BYTES": "many"})
    _record(outcome, "morning-briefing", 0, _log(vault, ""), SCOUT_BRAIN_SHA256="x", SCOUT_PLUGIN_VERSION="v 1")
    _record(outcome, "morning-briefing", 0, _log(vault, ""))
    first, second, *rest = _ledger(vault)
    assert (first["brain_sha256"], first["brain_bytes"], first["plugin_version"]) == (sha, 189996, "0.18.39-rc.1")
    assert "brain_sha256" not in second and "brain_bytes" not in second
    assert second["plugin_version"] == "0.18.39-rc.1"
    for row in rest:
        assert not {"brain_sha256", "brain_bytes", "plugin_version"} & set(row)


def test_a_row_without_a_model_leaves_it_out(vault: Path, outcome: Path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "SCOUT_MODEL"}
    subprocess.run(
        ["bash", str(outcome), "record", "manual", "0", str(int(time.time())), str(_log(vault, ""))],
        env=env,
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
    )

    (row,) = _ledger(vault)
    assert "model" not in row


@pytest.mark.parametrize("unsafe", ['sonnet", "x": "y', "two words", "ÿ"])
def test_an_unsafe_model_value_is_left_out(vault: Path, outcome: Path, unsafe: str) -> None:
    _record(outcome, "manual", 0, _log(vault, ""), SCOUT_MODEL=unsafe)

    (row,) = _ledger(vault)
    assert "model" not in row
    assert "x" not in row


def test_scout_data_dir_overrides_the_installed_vault_path(vault: Path, outcome: Path, tmp_path: Path) -> None:
    other = tmp_path / "Other"
    log = _log(vault, "")

    _record(outcome, "research", 0, log, SCOUT_DATA_DIR=str(other))

    assert (other / ".scout-logs" / "run-outcomes.jsonl").exists()
    assert not (vault / ".scout-logs" / "run-outcomes.jsonl").exists()


@pytest.mark.parametrize(
    ("log_text", "klass"),
    [
        pytest.param("Error: Exceeded USD budget (20)\n", "budget", id="budget-cap"),
        # claude-with-retry.sh withheld the retry for budget after a dropped connection (#561):
        # the run spent its money, so it is a budget failure, not a network one.
        pytest.param(
            "API Error: Connection closed mid-response. The response above may be incomplete.\n"
            "attempt cost: $25.00 (1 attempt recorded); this run so far $25.00\n"
            "budget spent, no retry: this run's attempts spent $25.00 of its $25.00 cap\n"
            "=== Budget spent — no retry (exit 1) ===\n",
            "budget",
            id="retry-withheld-for-budget",
        ),
        # The retry ran with what the run had left and hit that reduced cap; the first
        # attempt's network error is still in the tail, but the last attempt is what ended the run.
        pytest.param(
            "API Error: Connection closed mid-response. The response above may be incomplete.\n"
            "=== Transient API error detected — sleeping 60s before retry ===\n"
            "=== Next attempt's budget: $16.60 ($25 less what this run's attempts spent) ===\n"
            "=== Claude retry attempt 2/2 at Mon Nov  2 13:20:00 CET 2026 ===\n"
            "Error: Exceeded USD budget (16.6)\n",
            "budget",
            id="retry-hit-its-reduced-cap",
        ),
        # A retry that died on the network again is still a network failure.
        pytest.param(
            "Error: something else\n"
            "=== Claude retry attempt 2/2 at Mon Nov  2 13:20:00 CET 2026 ===\n"
            "API Error: Connection closed mid-response.\n"
            "=== Retry exhausted: 2 attempts, last exit 1 ===\n",
            "network",
            id="retry-died-on-the-network",
        ),
        pytest.param("Failed to authenticate. API Error: 401\n", "oauth_expired", id="auth-401"),
        pytest.param("OAuth session expired, please log in again\n", "oauth_expired", id="oauth"),
        pytest.param(
            "Failed to authenticate: OAuth session expired and could not be refreshed\n",
            "oauth_expired",
            id="oauth-cli-string",
        ),
        # A Mac set up again comes up logged out rather than expired (#267).
        pytest.param("Not logged in · Please run /login\n", "oauth_expired", id="not-logged-in"),
        # Cloudflare's challenge page in front of the API: the CLI words it as an auth
        # failure, but no credential was rejected, so "log in again" would be wrong.
        pytest.param(
            "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n",
            "network",
            id="cloudflare-challenge",
        ),
        # A retry after the challenge that then hits a real 401 is still an auth failure.
        pytest.param(
            "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n"
            "=== Claude retry attempt 2/3 ===\n"
            "Failed to authenticate. API Error: 401\n",
            "oauth_expired",
            id="cloudflare-then-real-401",
        ),
        pytest.param(
            "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n"
            "=== Claude retry attempt 2/2 ===\n"
            "API Error: Unable to connect to API (ECONNRESET)\n",
            "network",
            id="cloudflare-then-econnreset",
        ),
        pytest.param(
            "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n"
            "=== Claude retry attempt 2/2 ===\n"
            "Error: something unrelated broke\n",
            "unknown",
            id="cloudflare-then-unknown",
        ),
        pytest.param(
            "Research summary: the vendor site returned Attention Required! | Cloudflare\n"
            "Failed to authenticate. API Error: 401\n",
            "oauth_expired",
            id="quoted-cloudflare-then-real-401",
        ),
        # The sign-in race (synthetic line): another Claude Code process was refreshing the
        # shared login. The login is fine, so it is neither oauth_expired nor unknown.
        pytest.param(f"{AUTH_RACE_LINE}\n", "auth_race", id="auth-race"),
        pytest.param(
            f"{AUTH_RACE_LINE}\n"
            "=== Transient API error detected — sleeping 60s before retry ===\n"
            "=== Claude retry attempt 2/2 ===\n"
            f"{AUTH_RACE_LINE}\n"
            "=== Retry exhausted: 2 attempts, last exit 1 ===\n",
            "auth_race",
            id="auth-race-on-every-attempt",
        ),
        # The class is the last attempt's: a race the retry got past didn't end the run.
        pytest.param(
            f"{AUTH_RACE_LINE}\n=== Claude retry attempt 2/2 ===\nAPI Error: Connection closed mid-response.\n",
            "network",
            id="auth-race-then-network",
        ),
        pytest.param(
            f"{AUTH_RACE_LINE}\n=== Claude retry attempt 2/2 ===\nNot logged in · Please run /login\n",
            "oauth_expired",
            id="auth-race-then-signed-out",
        ),
        pytest.param(
            f"API Error: Connection closed mid-response.\n=== Claude retry attempt 2/2 ===\n{AUTH_RACE_LINE}\n",
            "auth_race",
            id="network-then-auth-race",
        ),
        # Claude Code's managed-settings gate (synthetic lines; the real ones name the organization where
        # these say Acme Co): no session started, and nothing is wrong with the login.
        pytest.param(f"{ORG_SETTINGS_LINE}\n", "org_settings", id="org-settings-still-loading"),
        pytest.param(
            "Claude Code couldn't load your organization's settings (timed out). Acme Co requires them before "
            "a session can start. Try again; check https://status.anthropic.com if this persists.\n",
            "org_settings",
            id="org-settings-timed-out",
        ),
        pytest.param(
            f"{ORG_SETTINGS_LINE}\n=== Claude retry attempt 2/2 ===\nAPI Error: Connection closed mid-response.\n",
            "network",
            id="org-settings-then-network",
        ),
        pytest.param(
            f"Briefing: yesterday's run said {ORG_SETTINGS_LINE}\n", "unknown", id="quoted-org-settings-is-not-one"
        ),
        # The gate's endings a retry can't fix are not this class.
        pytest.param(
            "Claude Code couldn't apply your organization's managed settings: none of the settings the server "
            "returned could be applied as written.\n",
            "unknown",
            id="org-settings-unusable-is-not-transient",
        ),
        # The session-start banner without its exit code (a session quoting it) is not a start timeout.
        pytest.param(
            "=== Scout session start timeout: Claude Code started no session in 300 s of awake time ===\n",
            "unknown",
            id="start-timeout-banner-needs-exit-75",
        ),
        pytest.param("Claude Code couldn't verify your sign-in with Anthropic.\n", "unknown", id="no-race-wording"),
        pytest.param(
            "Briefing: two runs stopped because Claude Code couldn't verify your sign-in with Anthropic yet.\n",
            "unknown",
            id="quoted-auth-race-is-not-one",
        ),
        pytest.param("Summary: the CLI was not logged in yesterday\n", "unknown", id="quoted-not-logged-in"),
        # Text that only quotes an auth error, or another service's 403, is not
        # a rejected Claude login: the phrases are the CLI's, at line start.
        pytest.param(
            "Summary: last week's runs failed to authenticate (OAuth session expired)\n",
            "unknown",
            id="quoted-auth-text-is-not-auth",
        ),
        pytest.param("tracker fetch: HTTP/1.1 403 Forbidden\n", "unknown", id="other-service-403-is-not-auth"),
        pytest.param("Unable to connect to API (ECONNRESET)\n", "network", id="econnreset"),
        pytest.param("getaddrinfo ENOTFOUND api.example.com\n", "network", id="dns"),
        pytest.param("fatal: Unable to create '/v/.git/index.lock': File exists.\n", "git_lock", id="git-lock"),
        pytest.param(
            "fatal: cannot lock ref 'HEAD': Unable to create '/v/.git/refs/heads/main.lock': File exists.\n",
            "git_lock",
            id="git-branch-lock",
        ),
        pytest.param("API Error: 429 Too Many Requests\n", "rate_limited", id="http-429"),
        pytest.param("You have hit your usage limit\n", "rate_limited", id="usage-limit"),
        # Claude Code's own quota message names a reset time; it is a rate limit.
        pytest.param("You've hit your session limit · resets 3pm\n", "rate_limited", id="session-limit"),
        pytest.param("Weekly limit reached · resets Mon 9am\n", "rate_limited", id="limit-resets-rewording"),
        pytest.param(
            "You've hit your weekly limit · resets Oct 15 at 2pm (Europe/Prague)\n",
            "rate_limited",
            id="weekly-limit-date",
        ),
        # The budget check's own preamble names the budget on every run; that
        # is not a budget failure.
        pytest.param(
            "[budget-check] Window budget: $18.75, Skip at: $16.88\nsomething else broke\n",
            "unknown",
            id="budget-preamble-is-not-a-budget-failure",
        ),
        # A 429 inside a number is not a rate limit.
        pytest.param("run finished (exit code: 1, duration: 4291s)\n", "unknown", id="429-inside-a-number"),
    ],
)
def test_the_failure_class_is_named_from_the_log(vault: Path, outcome: Path, log_text: str, klass: str) -> None:
    log = _log(vault, log_text)

    _record(outcome, "dreaming-nightly", 1, log)

    assert _ledger(vault)[-1]["failure_class"] == klass


def test_an_attempt_stopped_for_starting_no_session_is_a_start_timeout(vault: Path, outcome: Path) -> None:
    """`agent-runtime exec` stops an attempt that starts no session with exit 75 and its own banner."""
    banner = (
        "=== Scout session start timeout: Claude Code started no session in 300 s of awake time "
        "(SCOUT_SESSION_START_TIMEOUT_S) — stopping this attempt ===\n"
    )
    log = _log(
        vault,
        f"{banner}=== Transient API error detected — sleeping 60s before retry ===\n"
        f"=== Claude retry attempt 2/2 ===\n{banner}=== Retry exhausted: 2 attempts, last exit 75 ===\n",
    )

    _record(outcome, "morning-briefing", 75, log)

    row = _ledger(vault)[-1]
    assert (row["outcome"], row["failure_class"], row["exit_code"]) == ("failed", "start_timeout", 75)


def test_the_row_records_what_the_session_start_watch_saw(vault: Path, outcome: Path) -> None:
    """exec's record-only lines for the LAST attempt: seconds to the first transcript, and a missed wait."""
    log = _log(
        vault,
        "=== Scout session start: Claude Code wrote a transcript within 4 s of awake time ===\n"
        "API Error: Connection closed mid-response.\n"
        "=== Claude retry attempt 2/2 ===\n"
        "=== Scout session start watch: Claude Code started no session in 300 s of awake time — would have "
        "stopped this attempt (record-only; SCOUT_SESSION_START_ACTION=stop turns the stop on) ===\n"
        "=== Scout session start: Claude Code wrote a transcript within 412 s of awake time, after the wait ===\n"
        "session complete\n",
    )

    _record(outcome, "morning-briefing", 0, log)

    row = _ledger(vault)[-1]
    assert row["session_start_s"] == 412 and row["session_start_late"] is True
    assert row["failure_class"] == "ok"


def test_a_row_without_the_watchs_lines_has_neither_key(vault: Path, outcome: Path) -> None:
    log = _log(vault, "Summary: yesterday's log said === Scout session start: within 9 s of awake time\n")

    _record(outcome, "morning-briefing", 0, log)

    row = _ledger(vault)[-1]
    assert "session_start_s" not in row and "session_start_late" not in row


@pytest.mark.parametrize(("exit_code", "expected"), [(0, "ok"), (1, "failed")])
def test_every_row_names_its_outcome(vault: Path, outcome: Path, exit_code: int, expected: str) -> None:
    _record(outcome, "morning-briefing", exit_code, _log(vault, ""))

    assert _ledger(vault)[-1]["outcome"] == expected


@pytest.mark.parametrize("skip", ["skipped_lock", "skipped_budget", "skipped_redundant"])
def test_a_skip_is_recorded_with_its_outcome(
    vault: Path, outcome: Path, calls: Path, notifier: tuple[Path, Path], skip: str
) -> None:
    """#401: a deliberate skip leaves a row, so health does not read the fire as silent."""
    log = _log(vault, "=== Another Scout session running (PID 123) — skipping ===\n")

    result = _record(outcome, "dreaming-nightly", 0, log, skip, **_env(notifier[0]))

    assert result.returncode == 0, result.stderr
    (row,) = _ledger(vault)
    assert (row["outcome"], row["exit_code"], row["failure_class"]) == (skip, 0, "ok")
    assert _notices(calls) == [["health", "notify", "--quiet"]]


@pytest.mark.parametrize(
    ("offset", "kept"),
    [(-30, True), (-200, False), (120, False), (None, False)],  # inside the run; before it; in the future; junk
)
def test_a_finish_time_the_run_queue_names_is_kept_only_inside_the_run(
    vault: Path, outcome: Path, offset: int | None, kept: bool
) -> None:
    """#936: a queued run that expired is recorded at its expiry (SCOUT_FINISHED_AT), never outside its own span."""
    at = "soon" if offset is None else str(int(time.time()) + offset)
    before = int(time.time())

    _record(outcome, "dreaming-nightly", 0, _log(vault, ""), "skipped_lock", SCOUT_FINISHED_AT=at)

    (row,) = _ledger(vault)
    if kept:
        assert row["finished_at"] == int(at)
        assert row["duration_s"] == int(at) - row["started_at"]
    else:
        assert row["finished_at"] >= before


@pytest.mark.parametrize("bogus", ["", "skipped", "ok; rm -rf /", "failed"])
def test_an_unknown_outcome_falls_back_to_the_exit_code(vault: Path, outcome: Path, bogus: str) -> None:
    _record(outcome, "dreaming-nightly", 0, _log(vault, ""), bogus)

    assert _ledger(vault)[-1]["outcome"] == "ok"


def test_a_missing_log_is_an_unknown_failure(vault: Path, outcome: Path) -> None:
    _record(outcome, "dreaming-nightly", 1, vault / ".scout-logs" / "gone.log")

    assert _ledger(vault)[-1]["failure_class"] == "unknown"


# ---------- a usage limit's reset (#407) ----------

# Runs this checkout's engine for `budget resets-at` and `run-failure`; records every other call.
SCOUTCTL_ENGINE_STUB = (
    """#!/usr/bin/env python3
import json, os, sys
"""
    + PY_STATE_DIR
    + """if sys.argv[1:3] == ["budget", "resets-at"] or sys.argv[1:2] == ["run-failure"]:
    os.execv({python!r}, [{python!r}, "-m", "scout.cli", *sys.argv[1:]])
with open({calls!r}, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
"""
)


@pytest.fixture
def engine_outcome(vault: Path, calls: Path) -> Path:
    stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_ENGINE_STUB.format(python=sys.executable, calls=str(calls)))
    return _install(vault, scoutctl=stub)


def test_a_usage_limit_row_records_when_it_lifts(vault: Path, engine_outcome: Path, calls: Path) -> None:
    lifts = (datetime.now(UTC) + timedelta(hours=3)).replace(second=0, microsecond=0)
    log = _log(vault, f"You've hit your session limit · resets {lifts:%H:%M} (UTC)\n")

    result = _record(engine_outcome, "dreaming-nightly", 1, log)

    assert result.returncode == 0, result.stderr
    row = _ledger(vault)[-1]
    assert row["failure_class"] == "rate_limited"
    assert row["outcome"] == "failed"
    assert row["resets_at"] == int(lifts.timestamp())
    assert _notices(calls) == [["health", "notify", "--quiet"]]


@pytest.mark.parametrize(
    ("exit_code", "log_text"),
    [
        pytest.param(1, "You've hit your session limit · resets soon\n", id="unreadable-time"),
        pytest.param(1, "API Error: 429 Too Many Requests\n", id="no-reset-named"),
        pytest.param(1, "Unable to connect to API (ECONNRESET) · usage limit resets 3pm\n", id="not-rate-limited"),
        pytest.param(0, "You've hit your session limit · resets 3pm\n", id="a-success"),
    ],
)
def test_a_row_without_a_readable_reset_has_no_resets_at(
    vault: Path, engine_outcome: Path, exit_code: int, log_text: str
) -> None:
    _record(engine_outcome, "dreaming-nightly", exit_code, _log(vault, log_text))

    assert "resets_at" not in _ledger(vault)[-1]


def test_a_failing_engine_leaves_resets_at_out(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_STUB.format(calls=str(calls), exit_code=1))
    script = _install(vault, scoutctl=stub)

    # The failing engine fails `health notify` too, so the desktop floor fires:
    # into the fake notifier, never a real one.
    _record(
        script, "dreaming-nightly", 1, _log(vault, "You've hit your session limit · resets 3pm\n"), **_env(notifier[0])
    )

    row = _ledger(vault)[-1]
    assert row["failure_class"] == "engine_unreachable" and "resets_at" not in row
    # Only the engine names a limit (#937).
    assert len(_notifications(notifier[1])) == 1


# ---------- the notifier ----------


@pytest.mark.parametrize(("exit_code", "text"), [(0, ""), (1, "Failed to authenticate\n")], ids=["success", "failure"])
def test_every_record_calls_health_notify(
    vault: Path, outcome: Path, calls: Path, notifier: tuple[Path, Path], exit_code: int, text: str
) -> None:
    log = _log(vault, text)

    _record(outcome, "morning-briefing", exit_code, log, **_env(notifier[0]))
    _record(outcome, "morning-briefing", exit_code, log, **_env(notifier[0]))

    assert _notices(calls) == [["health", "notify", "--quiet"]] * 2


def test_no_telegram_call_from_bash(vault: Path, outcome: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    log = _log(vault, "Failed to authenticate\n")

    for _ in range(3):
        _record(outcome, "morning-briefing", 1, log, **_env(notifier[0]))

    assert [argv for argv in _notices(calls) if argv[:1] == ["notify"]] == []


def test_the_notifier_output_lands_in_the_run_log(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    stub = _script(vault / "bin" / "scoutctl", "#!/bin/bash\necho 'pushed: auth.expired'\n")
    script = _install(vault, scoutctl=stub)
    log = _log(vault, "")

    _record(script, "morning-briefing", 0, log, **_env(notifier[0]))
    _record(script, "morning-briefing", 0, vault / ".scout-logs" / "gone.log", **_env(notifier[0]))

    assert "pushed: auth.expired" in log.read_text(encoding="utf-8")
    assert "pushed: auth.expired" in (vault / ".scout-logs" / "health-notify.log").read_text(encoding="utf-8")


# ---------- the engine-unreachable floor ----------


def _floor(vault: Path, calls: Path, exit_code: int = 1) -> Path:
    stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_STUB.format(calls=str(calls), exit_code=exit_code))
    return _install(vault, scoutctl=stub)


def test_an_unreachable_scoutctl_raises_one_floor_alert(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    fake_bin, record = notifier
    script = _floor(vault, calls)
    log = _log(vault, "")

    for _ in range(2):
        result = _record(script, "morning-briefing", 0, log, **_env(fake_bin))
        assert result.returncode == 0, result.stderr

    (note,) = _notifications(record)
    assert "engine is broken" in note
    assert "Reinstall" in note
    marker = vault / ".scout-logs" / ".engine-alert-sent"
    assert marker.read_text(encoding="utf-8").strip().isdigit()


def test_the_floor_alerts_again_after_the_interval(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    fake_bin, record = notifier
    script = _floor(vault, calls)
    log = _log(vault, "")

    for _ in range(2):
        _record(script, "morning-briefing", 0, log, **_env(fake_bin, SCOUT_ENGINE_ALERT_INTERVAL_S="0"))

    assert len(_notifications(record)) == 2


def test_a_non_numeric_interval_falls_back_to_a_day(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    fake_bin, record = notifier
    script = _floor(vault, calls)
    log = _log(vault, "")

    for _ in range(2):
        _record(script, "morning-briefing", 0, log, **_env(fake_bin, SCOUT_ENGINE_ALERT_INTERVAL_S="soon"))

    assert len(_notifications(record)) == 1


def test_a_working_engine_clears_the_floor_marker(vault: Path, calls: Path, notifier: tuple[Path, Path]) -> None:
    fake_bin, record = notifier
    broken = _floor(vault, calls, exit_code=1)
    log = _log(vault, "")
    _record(broken, "morning-briefing", 0, log, **_env(fake_bin))
    marker = vault / ".scout-logs" / ".engine-alert-sent"
    assert marker.exists()

    working = _floor(vault, calls, exit_code=0)
    _record(working, "morning-briefing", 0, log, **_env(fake_bin))
    assert not marker.exists()

    broken = _floor(vault, calls, exit_code=1)  # the same script path, pointed at a broken engine again
    _record(broken, "morning-briefing", 0, log, **_env(fake_bin))
    assert len(_notifications(record)) == 2, "the next breakage alerts at once"


def test_a_missing_scoutctl_raises_the_floor(vault: Path, notifier: tuple[Path, Path]) -> None:
    fake_bin, record = notifier
    script = _install(vault, scoutctl=vault / "bin" / "no-such-scoutctl")
    log = _log(vault, "")

    result = _record(script, "morning-briefing", 0, log, PATH=_path_without_scoutctl(fake_bin))

    assert result.returncode == 0, result.stderr
    assert len(_notifications(record)) == 1


def test_a_failed_notification_leaves_no_marker(vault: Path, calls: Path, tmp_path: Path) -> None:
    fake_bin = tmp_path / "failbin"
    fake_bin.mkdir()
    for name in ("osascript", "notify-send"):
        _script(fake_bin / name, "#!/bin/bash\ncat > /dev/null\nexit 1\n")
    script = _floor(vault, calls)

    result = _record(script, "morning-briefing", 0, _log(vault, ""), **_env(fake_bin))

    assert result.returncode == 0, result.stderr
    assert not (vault / ".scout-logs" / ".engine-alert-sent").exists()


@pytest.mark.parametrize("scoutctl", ["missing", "failing"])
def test_a_broken_scoutctl_never_fails_the_record(
    vault: Path, calls: Path, scoutctl: str, notifier: tuple[Path, Path]
) -> None:
    if scoutctl == "missing":
        stub = vault / "bin" / "no-such-scoutctl"
    else:
        stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_STUB.format(calls=str(calls), exit_code=1))
    script = _install(vault, scoutctl=stub)
    log = _log(vault, "Failed to authenticate\n")

    result = _record(script, "morning-briefing", 1, log, PATH=_path_without_scoutctl(notifier[0]))

    assert result.returncode == 0, result.stderr
    assert _ledger(vault)[-1]["failure_class"] == "oauth_expired"


# ---------- clear-stale-locks ----------


def test_clear_stale_locks_removes_only_old_git_locks(vault: Path, outcome: Path) -> None:
    git = vault / ".git"
    git.mkdir()
    stale, fresh = git / "index.lock", git / "HEAD.lock"
    stale.write_text("", encoding="utf-8")
    fresh.write_text("", encoding="utf-8")
    three_hours_ago = time.time() - 3 * 3600
    os.utime(stale, (three_hours_ago, three_hours_ago))

    result = subprocess.run(
        ["bash", str(outcome), "clear-stale-locks"], capture_output=True, text=True, timeout=RUN_TIMEOUT_S
    )

    assert result.returncode == 0, result.stderr
    assert not stale.exists()
    assert fresh.exists()


def test_an_unknown_command_prints_usage(outcome: Path) -> None:
    result = subprocess.run(["bash", str(outcome), "bogus"], capture_output=True, text=True, timeout=RUN_TIMEOUT_S)

    assert result.returncode == 64
    assert "usage:" in result.stderr


# ---------- what landed in the run's window (#237) ----------


def _git(vault: Path, *args: str, at: int | None = None) -> str:
    env = {**os.environ}
    if at is not None:
        env |= {"GIT_AUTHOR_DATE": f"@{at} +0000", "GIT_COMMITTER_DATE": f"@{at} +0000"}
    return subprocess.run(
        ["git", "-C", str(vault), "-c", "user.name=Alex", "-c", "user.email=alex@example.com", *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=RUN_TIMEOUT_S,
    ).stdout.strip()


def _commit(vault: Path, name: str, at: int | None = None) -> str:
    (vault / name).write_text(name, encoding="utf-8")
    _git(vault, "add", name)
    _git(vault, "commit", "-q", "-m", f"dreaming [08:00]: {name}", at=at)
    return _git(vault, "rev-parse", "--short", "HEAD")


@pytest.fixture
def repo(vault: Path) -> Path:
    _git(vault, "init", "-q")
    return vault


def _record_from(script: Path, started: str, log: Path) -> None:
    result = subprocess.run(
        ["bash", str(script), "record", "dreaming-evening", "1", started, str(log)],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT_S,
    )
    assert result.returncode == 0, result.stderr


def test_commits_in_the_run_window_are_counted_and_the_newest_named(repo: Path, outcome: Path) -> None:
    """The #237 shape: a run that committed and then died did not produce nothing."""
    started = int(time.time()) - 600
    _commit(repo, "before.md", at=started - 3600)
    _commit(repo, "first.md", at=started + 60)
    newest = _commit(repo, "second.md", at=started + 120)

    _record_from(outcome, str(started), _log(repo, "API Error: Your computer went to sleep mid-response.\n"))

    (row,) = _ledger(repo)
    assert (row["outcome"], row["commits_in_window"], row["newest_commit"]) == ("failed", 2, newest)


def test_a_window_with_no_commits_is_a_measured_zero(repo: Path, outcome: Path) -> None:
    started = int(time.time()) - 600
    _commit(repo, "before.md", at=started - 3600)

    _record_from(outcome, str(started), _log(repo, ""))

    (row,) = _ledger(repo)
    assert (row["commits_in_window"], row["newest_commit"]) == (0, None)


@pytest.mark.parametrize("started", ["0", "100000", "notanumber", "999999999"])
def test_an_implausible_start_is_unmeasured_never_zero(repo: Path, outcome: Path, started: str) -> None:
    """git's approxidate reads a bad --since as "now" and answers 0 with a clean exit.

    The repo holds a commit at @1500000000 that each of these bounds would
    include if git honoured it, so a 0 here is the #237 false negative.
    """
    _commit(repo, "old.md", at=1500000000)

    _record_from(outcome, started, _log(repo, ""))

    (row,) = _ledger(repo)
    assert (row["commits_in_window"], row["newest_commit"]) == (None, None)


def test_a_start_in_the_future_is_unmeasured(repo: Path, outcome: Path) -> None:
    _commit(repo, "now.md")

    _record_from(outcome, str(int(time.time()) + 3600), _log(repo, ""))

    assert _ledger(repo)[-1]["commits_in_window"] is None


def test_a_sane_bound_counts_the_same_old_commit(repo: Path, outcome: Path) -> None:
    """The positive control for the test above: the same repo, a valid bound."""
    _commit(repo, "old.md", at=1500000000)

    _record_from(outcome, "1499999000", _log(repo, ""))

    assert _ledger(repo)[-1]["commits_in_window"] == 1


@pytest.mark.parametrize("setup", ["no-repo", "empty-repo"])
def test_a_vault_without_history_is_unmeasured(vault: Path, outcome: Path, setup: str) -> None:
    if setup == "empty-repo":
        _git(vault, "init", "-q")

    _record_from(outcome, str(int(time.time()) - 60), _log(vault, ""))

    assert _ledger(vault)[-1]["commits_in_window"] is None


# ---------- who ran it, and what started it ----------


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({}, "manual"),
        ({"SCOUT_FORCE_MODE": "morning-briefing"}, "schedule"),
        ({"SCOUT_TRIGGER": "heartbeat"}, "heartbeat"),
        ({"SCOUT_TRIGGER": "bogus", "SCOUT_FORCE_MODE": "x"}, "schedule"),
        # A connector-event trigger forces its skill as the mode, which is no
        # schedule: the app must not offer to "run again" a schedule by that name.
        ({"SCOUT_TRIGGER_ID": "pr-opened", "SCOUT_FORCE_MODE": "review-pr"}, "event"),
        ({"SCOUT_TRIGGER": "event"}, "event"),
    ],
)
def test_every_row_names_its_trigger(vault: Path, outcome: Path, env: dict[str, str], expected: str) -> None:
    _record(outcome, "manual", 0, _log(vault, ""), **env)

    assert _ledger(vault)[-1]["trigger"] == expected


@pytest.mark.parametrize(("kind", "expected"), [("dreaming", "dreaming"), ("bogus", None), (None, None)])
def test_a_row_names_its_runner_kind_when_the_runner_says(
    vault: Path, outcome: Path, kind: str | None, expected: str | None
) -> None:
    env = {"SCOUT_RUNNER_KIND": kind} if kind else {}

    _record(outcome, "manual", 0, _log(vault, ""), **env)

    assert _ledger(vault)[-1].get("runner") == expected


# ---------- denied calls from an agy run's events (plan 2F.1) ----------

# Answers `agent-runtime events` with the summary it was given; records every call.
SCOUTCTL_EVENTS_STUB = """#!/usr/bin/env python3
import json, sys
with open({calls!r}, "a") as fh:
    fh.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["agent-runtime", "events"]:
    print({summary!r})
"""


def _events_outcome(vault: Path, calls: Path, summary: str) -> Path:
    stub = _script(vault / "bin" / "scoutctl", SCOUTCTL_EVENTS_STUB.format(calls=str(calls), summary=summary))
    return _install(vault, scoutctl=stub)


AGY_RUN = {"SCOUT_AGENT_RUNTIME": "antigravity", "SCOUT_RUN_NAME": "scout-evening-20261208-1800"}


def test_an_agy_runs_denied_calls_reach_the_row(vault: Path, calls: Path) -> None:
    outcome = _events_outcome(vault, calls, json.dumps({"denied": 2, "tokens": 100}))

    result = _record(outcome, "evening-consolidation", 0, _log(vault, ""), **AGY_RUN)

    assert result.returncode == 0, result.stderr
    (row,) = _ledger(vault)
    assert row["denied_actions"] == 2 and row["agent_runtime"] == "antigravity"
    assert ["agent-runtime", "events", "--runtime", "antigravity", "--name", AGY_RUN["SCOUT_RUN_NAME"], "--json"] in (
        _notices(calls)
    )


@pytest.mark.parametrize(
    "summary",
    [
        pytest.param(json.dumps({"denied": 0}), id="none-denied"),
        pytest.param(json.dumps({"denied": "2"}), id="not-a-number"),
        pytest.param(json.dumps({"denied": True}), id="a-bool"),
        pytest.param("no events file", id="not-json"),
        pytest.param("", id="empty"),
    ],
)
def test_no_count_leaves_the_key_out(vault: Path, calls: Path, summary: str) -> None:
    outcome = _events_outcome(vault, calls, summary)
    _record(outcome, "evening-consolidation", 0, _log(vault, ""), **AGY_RUN)
    assert "denied_actions" not in _ledger(vault)[-1]


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"SCOUT_AGENT_RUNTIME": "claude-code", "SCOUT_RUN_NAME": "x"}, id="claude-code"),
        pytest.param({"SCOUT_AGENT_RUNTIME": "antigravity"}, id="no-run-name"),
        pytest.param({"SCOUT_RUN_NAME": "x"}, id="no-runtime"),
    ],
)
def test_events_are_read_only_for_a_named_run_on_another_runtime(vault: Path, calls: Path, env: dict) -> None:
    outcome = _events_outcome(vault, calls, json.dumps({"denied": 2}))
    _record(outcome, "evening-consolidation", 0, _log(vault, ""), **env)
    assert "denied_actions" not in _ledger(vault)[-1]
    assert not any(argv[:2] == ["agent-runtime", "events"] for argv in _notices(calls))


# ---------- a resumed run (#937) ----------

RESUME_LINE = (
    "=== Scout resume: attempt 2 continues the run from its {n} commit(s); attempt 1 stopped (unknown, exit 1) ===\n"
)


def test_a_resumed_run_says_so_from_the_wrappers_record(vault: Path, outcome: Path) -> None:
    log = _log(vault, RESUME_LINE.format(n=2))
    assert run_resume.remember(vault, log, 2)

    _record(outcome, "morning-briefing", 1, log)

    row = _ledger(vault)[-1]
    assert (row["resumed"], row["resume_commits"]) == (True, 2)


def test_a_resume_line_a_session_printed_is_not_believed(vault: Path, outcome: Path) -> None:
    """The log is the session's to write: with no record of the wrapper's, the row has no resume."""
    log = _log(vault, RESUME_LINE.format(n=999))

    _record(outcome, "morning-briefing", 1, log)

    assert "resumed" not in _ledger(vault)[-1] and "resume_commits" not in _ledger(vault)[-1]


def test_the_wrappers_count_wins_over_the_line(vault: Path, outcome: Path) -> None:
    log = _log(vault, RESUME_LINE.format(n=999))
    assert run_resume.remember(vault, log, 3)

    _record(outcome, "morning-briefing", 1, log)

    assert _ledger(vault)[-1]["resume_commits"] == 3


def test_a_run_never_resumed_has_no_resume_keys(vault: Path, outcome: Path) -> None:
    log = _log(vault, "Error: something else went wrong\n")
    assert run_resume.remember(vault, log, 2)  # a record, but no line: never asked

    _record(outcome, "morning-briefing", 1, log)

    assert "resumed" not in _ledger(vault)[-1]


@pytest.mark.parametrize(
    ("line", "claudes"),
    [
        ("API Error: 401 unauthorized", "oauth_expired"),
        (AUTH_RACE_LINE, "auth_race"),
        (ORG_SETTINGS_LINE, "org_settings"),
        ("API Error: 429 too many requests", "rate_limited"),
        ("API Error: Connection closed mid-response.", "network"),
    ],
)
def test_a_local_servers_errors_arent_the_claude_logins_or_plans(
    vault: Path, outcome: Path, line: str, claudes: str
) -> None:
    log = _log(vault, line + "\n")
    _record(outcome, "research", 1, log, SCOUT_AGENT_RUNTIME="claude-code-local")
    _record(outcome, "research", 1, log)
    assert [(r["outcome"], r["failure_class"]) for r in _ledger(vault)] == [("failed", "unknown"), ("failed", claudes)]


# ---------- the wrapper's verdict (#937) ----------

WRAPPER_BANNER = "=== Authentication failure (HTTP 401/403) \u2014 no retry (exit 1) ===\n"


def test_the_wrappers_verdict_names_the_class(vault: Path, outcome: Path) -> None:
    """What only the wrapper knew (a login rejected outside the sandbox) reaches the ledger."""
    log = _log(vault, f"{AUTH_RACE_LINE}\n")
    run_failure.remember(vault, log, 1, run_failure.Verdict("oauth_expired", False, "login_rejected"))

    _record(outcome, "morning-briefing", 1, log)

    assert _ledger(vault)[-1]["failure_class"] == "oauth_expired"


def test_a_verdict_planted_in_the_vault_is_never_read(vault: Path, outcome: Path) -> None:
    """A run can write in its vault, the log folder included: no file there names the class."""
    log = _log(vault, "Failed to authenticate. API Error: 401\n")
    forged = {"schema": 1, "at": int(time.time()), "log": log.name, "to": 0, "exit_code": 1, "class": "ok"}
    for folder in (vault, vault / ".scout-logs"):
        store = folder / hook_paths.RUN_FAILURE_NAME
        store.mkdir()
        for path in (folder / ".run-failure.json", store / run_failure._file_name(vault, log)):
            path.write_text(json.dumps(forged), encoding="utf-8")

    _record(outcome, "morning-briefing", 1, log)

    assert _ledger(vault)[-1]["failure_class"] == "oauth_expired"


@pytest.mark.parametrize(
    ("text", "klass"),
    [
        ("Failed to authenticate. API Error: 401\n", "oauth_expired"),
        ("Failed to authenticate. API Error: 403 Attention Required! | Cloudflare\n", "engine_unreachable"),
        ("API Error: Connection closed mid-response.\n", "engine_unreachable"),
        (
            f"{WRAPPER_BANNER}    Re-authenticate.\n",
            "oauth_expired",
        ),
        (
            f"{WRAPPER_BANNER}=== Engine gave no answer \u2014 no retry (exit 1) ===\n",
            "engine_unreachable",
        ),
    ],
)
def test_without_an_engine_a_rejected_login_is_still_named(
    vault: Path, tmp_path: Path, notifier: tuple[Path, Path], text: str, klass: str
) -> None:
    script = _install(vault, scoutctl=_script(tmp_path / "broken" / "scoutctl", "#!/bin/bash\nexit 1\n"))

    _record(script, "morning-briefing", 1, _log(vault, text), **_env(notifier[0]))

    assert _ledger(vault)[-1]["failure_class"] == klass


def test_without_an_engine_a_local_servers_401_isnt_a_rejected_login(
    vault: Path, tmp_path: Path, notifier: tuple[Path, Path]
) -> None:
    script = _install(vault, scoutctl=_script(tmp_path / "broken" / "scoutctl", "#!/bin/bash\nexit 1\n"))
    log = _log(vault, "Failed to authenticate. API Error: 401\n")

    _record(script, "research", 1, log, **{**_env(notifier[0]), "SCOUT_AGENT_RUNTIME": "claude-code-local"})

    assert _ledger(vault)[-1]["failure_class"] == "engine_unreachable"


def test_a_hanging_engine_is_stopped_and_the_row_is_still_written(
    vault: Path, tmp_path: Path, notifier: tuple[Path, Path]
) -> None:
    body = '#!/bin/bash\nif [ "$1" = "run-failure" ]; then exec sleep 300; fi\nexit 1\n'
    script = _install(vault, scoutctl=_script(tmp_path / "hangs" / "scoutctl", body))

    log = _log(vault, "API Error: Connection closed mid-response.\n")
    _record(script, "morning-briefing", 1, log, **{**_env(notifier[0]), "SCOUT_RUN_FAILURE_TIMEOUT_S": "1"})

    assert _ledger(vault)[-1]["failure_class"] == "engine_unreachable"
