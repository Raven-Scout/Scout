"""``auth_cache``: a run home's sign-in as the doctor or ``install --check`` last found it (#904 review).

The account's home is the per-test HOME (conftest), so the store and every template are under the test's own
folder. No real agy starts: ``auth_status`` is stubbed, or agy is a shell stand-in.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from scout.agent_runtimes import auth_cache, run_home
from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes.antigravity import Antigravity
from scout.agent_runtimes.base import TIER_F_REQUIRES, Capability, RuntimeAuth
from scout.kb import hook_paths
from tests._agent_runtimes import DummyRuntime

RID = "antigravity"
OUT = RuntimeAuth(signed_in=False, mode="per-run home", detail="not signed in (per-run home)")
IN = RuntimeAuth(signed_in=True, mode="login", detail="Google sign-in (agy models answered)")


@pytest.fixture(autouse=True)
def _account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    monkeypatch.setenv("PATH", "/usr/bin:/bin")  # never the owner's own agy


def _template() -> Path:
    template = run_home.make_template(RID)
    (template / ".gemini" / "config").mkdir(parents=True)
    (template / ".gemini" / "antigravity-cli").mkdir()
    return template


class Counting:
    """A stand-in for Antigravity.auth_status that counts its calls."""

    def __init__(self, answer: RuntimeAuth) -> None:
        self.answer = answer
        self.calls = 0

    def __call__(self, _self: object, _binary: Path) -> RuntimeAuth:
        self.calls += 1
        return self.answer


def test_the_store_is_an_owner_only_store_under_the_account_home() -> None:
    assert auth_cache.store_path() == hook_paths.account_home() / ".local/state/scout" / hook_paths.AGENT_AUTH_NAME
    assert hook_paths.AGENT_AUTH_NAME in hook_paths.OWNER_STATE_NAMES


def test_no_template_is_signed_out_without_a_record() -> None:
    got = auth_cache.cached(RID)
    assert got is not None and got.signed_in is False
    assert got.detail == "no run template yet (scoutctl agent-runtime install antigravity)"
    assert auth_cache.record(RID, OUT) is False  # nothing to key it on
    assert not auth_cache.store_path().exists()


def test_a_record_is_read_back_while_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    _template()
    assert auth_cache.cached(RID) is None
    assert auth_cache.record(RID, IN, now=1000.0)
    assert auth_cache.cached(RID, now=1000.0 + auth_cache.TTL_S - 1) == IN
    assert auth_cache.cached(RID, now=1000.0 + auth_cache.TTL_S) is None  # stale
    assert auth_cache.cached(RID, now=999.0) is None  # from the future: not trusted
    # Signed out holds until the template changes (signing in changes it), whatever its age (#904 re-review, N1).
    assert auth_cache.record(RID, OUT, now=1000.0)
    assert auth_cache.cached(RID, now=1000.0 + 30 * auth_cache.TTL_S) == OUT
    path = auth_cache.store_path()
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    data = json.loads(path.read_text())
    assert data["schema"] == auth_cache.SCHEMA and set(data["runtimes"][RID]) == {
        "stamp",
        "checked_at",
        "signed_in",
        "mode",
        "detail",
    }


def test_a_changed_template_makes_the_record_stale() -> None:
    template = _template()
    auth_cache.record(RID, OUT)
    assert auth_cache.cached(RID) == OUT
    (template / ".gemini" / "antigravity-cli" / "token").write_text("x")  # what a sign-in might leave
    assert auth_cache.cached(RID) is None
    auth_cache.record(RID, IN)
    assert auth_cache.cached(RID) == IN
    (template / ".gemini" / "config" / "projects").mkdir()
    assert auth_cache.cached(RID) is None


def test_cant_tell_isnt_recorded() -> None:
    _template()
    assert auth_cache.record(RID, RuntimeAuth(signed_in=None, mode="login", detail="agy models exited 3")) is False
    assert auth_cache.cached(RID) is None


@pytest.mark.parametrize(
    "content",
    ["{nope", "[]", '{"schema": 99, "runtimes": {}}', '{"schema": 1, "runtimes": {"antigravity": {"stamp": 1}}}'],
)
def test_an_unreadable_store_is_no_record(content: str) -> None:
    _template()
    path = auth_cache.store_path()
    path.parent.mkdir(parents=True)
    path.write_text(content)
    assert auth_cache.cached(RID) is None
    assert auth_cache.record(RID, OUT)  # and is replaced by the next answer
    assert auth_cache.cached(RID) == OUT


def test_an_unwritable_store_is_not_an_error() -> None:
    """A run's sandbox, or a store folder that isn't one: the answer just isn't recorded."""
    _template()
    blocker = auth_cache.store_path().parent
    blocker.parent.mkdir(parents=True)
    blocker.write_text("not a folder\n")
    assert auth_cache.record(RID, OUT) is False
    assert auth_cache.cached(RID) is None


def test_no_account_home_is_no_template(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "account_home", lambda: hook_paths.NO_ACCOUNT_HOME)
    assert auth_cache.stamp(RID) is None and auth_cache.cached(RID) == auth_cache.no_template(RID)


def test_a_link_on_the_way_to_the_store_is_never_followed(tmp_path: Path) -> None:
    """The owner's write opens each folder from the account's home with no link followed (review of #1154)."""
    _template()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    state = hook_paths.account_home() / ".local" / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "scout").symlink_to(elsewhere)
    assert auth_cache.record(RID, IN) is False
    assert list(elsewhere.iterdir()) == []


def test_status_asks_once_then_reads_the_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _template()
    asked = Counting(OUT)
    monkeypatch.setattr(Antigravity, "auth_status", lambda self, b: asked(self, b))
    binary = tmp_path / "agy"
    assert auth_cache.status(Antigravity(), binary) == OUT and asked.calls == 1
    assert auth_cache.status(Antigravity(), binary) == OUT and asked.calls == 1  # the record
    assert auth_cache.status(Antigravity(), binary, refresh=True) == OUT and asked.calls == 2  # the doctor's


def test_only_the_owner_records(monkeypatch: pytest.MonkeyPatch) -> None:
    """A run (even one unsandboxed, with a fake agy on PATH, running the doctor) can't write the record: the same
    owner check as lab.vouch's (#904 re-review, N3)."""
    from scout.sandbox import broker

    _template()
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "a scheduled run's wrapper is an ancestor")
    assert auth_cache.record(RID, IN) is False and not auth_cache.store_path().exists()

    def broken(env: object, vault: object) -> None:
        raise RuntimeError("ps")

    monkeypatch.setattr(broker, "scheduled_caller", broken)
    assert auth_cache.record(RID, IN) is False


def test_status_of_another_runtime_is_its_own_auth_status(tmp_path: Path) -> None:
    dummy = DummyRuntime("dummy", provider="openai", caps=frozenset(), binary=tmp_path / "x")
    assert auth_cache.status(dummy, tmp_path / "x") == dummy.auth_status(tmp_path / "x")  # type: ignore[arg-type]
    assert not auth_cache.store_path().exists()


# -- rule 4c ----------------------------------------------------------------------------------------------------


def test_the_check_refuses_a_run_the_record_says_is_signed_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.agent_runtimes import install

    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True)
    dummy = DummyRuntime(RID, provider="google", caps=TIER_F_REQUIRES | {Capability.BUDGET_CAP}, binary=Path("/x"))
    template = _template()
    for rel in install.FIRST_START_FILES[RID]:
        (template / rel).parent.mkdir(parents=True, exist_ok=True)
        (template / rel).write_text("{}\n")
    install.install(RID, binary=None)  # Scout's hooks: rule 4b passes

    # The check only reads the record: it never starts agy or refreshes the record before a run.
    monkeypatch.setattr(auth_cache, "status", lambda *a, **k: pytest.fail("the check refreshed the record"))

    def refusal() -> rt_check.Refusal | None:
        return rt_check.check(vault, dummy, reader="autonomous", mode="research", interactive=False)  # type: ignore[arg-type]

    r = refusal()
    assert r is not None and r.code == "provider_not_consented"  # no record: not a refusal
    auth_cache.record(RID, OUT)
    r = refusal()
    assert r is not None and (r.code, r.exit_code) == ("signed_out", rt_check.EXIT_REFUSE)
    assert r.reason == (
        "Dummy CLI isn't signed in for scheduled runs (not signed in (per-run home)); "
        f"run scoutctl agent-runtime signin {RID}"
    )
    assert "signed_out" in rt_check.REFUSAL_CODES
    auth_cache.record(RID, OUT, now=time.time() - 30 * auth_cache.TTL_S)
    r = refusal()
    assert r is not None and r.code == "signed_out"  # without the app's doctor too: signed out holds (N1)
    (template / ".gemini" / "config" / "projects" / "more").mkdir()  # the template changed: no longer known
    r = refusal()
    assert r is not None and r.code == "provider_not_consented"  # no fresh record isn't a refusal
    auth_cache.record(RID, IN)
    r = refusal()
    assert r is not None and r.code == "provider_not_consented"
