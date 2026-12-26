"""Which sessions the session-tokens Stop hook counts (#924).

The plugin's hooks run in every Claude Code session on the machine. A session that is not a
scheduled run (no SCOUT_MODE) and whose vault nothing names (no SCOUT_DATA_DIR, no vault around its
``cwd``) is not counted: no transcript read, no row, no offsets file. Runs and sessions inside a vault
are counted as before. The conftest gives each test an empty HOME and scrubs SCOUT_*, so the default
vault is ``$HOME/Scout``.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout import paths
from scout.hooks import session_tokens

MODEL = "claude-opus-5"


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    monkeypatch.delenv("SESSION_TOKENS_TRACKER", raising=False)
    monkeypatch.setattr(session_tokens, "_POLL_ATTEMPTS", 1)
    monkeypatch.setattr(session_tokens, "_POLL_INTERVAL_S", 0.0)


@pytest.fixture
def reliance_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """The reliance pass, recorded instead of run: it has its own rules and is not under test here."""
    calls: list[dict] = []
    monkeypatch.setattr(session_tokens, "_record_reliance", lambda payload, *_a: calls.append(payload))
    return calls


def _vault(where: Path) -> Path:
    where.mkdir(parents=True, exist_ok=True)
    (where / paths.VAULT_MARKER).write_text("{}\n", encoding="utf-8")
    return where


def _transcript(path: Path, turns: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {
            "type": "assistant",
            "message": {
                "id": f"msg_{n}",
                "role": "assistant",
                "model": MODEL,
                "usage": {"input_tokens": 10, "output_tokens": 100, "cache_read_input_tokens": 0},
            },
        }
        for n in range(turns)
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _stop(transcript: Path, cwd: str | None, session_id: str = "sess-a"):
    body: dict[str, str] = {"session_id": session_id, "transcript_path": str(transcript)}
    if cwd is not None:
        body["cwd"] = cwd
    return session_tokens.run(stdin=io.StringIO(json.dumps(body)))


def _rows(vault: Path) -> list[dict]:
    path = vault / ".scout-logs" / "session-tokens.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _home() -> Path:
    return Path(os.environ["HOME"])


# -- not counted --------------------------------------------------------------------


def test_an_interactive_session_outside_every_vault_leaves_nothing(tmp_path: Path, reliance_calls: list) -> None:
    default = _vault(_home() / "Scout")  # the default vault exists, as on an install
    elsewhere = tmp_path / "some-repo"
    elsewhere.mkdir()
    transcript = _transcript(tmp_path / "t.jsonl")

    assert _stop(transcript, str(elsewhere)) is None

    assert not (default / ".scout-logs").exists()  # no row, no offsets folder, no sweep stamp
    assert reliance_calls and reliance_calls[0]["cwd"] == str(elsewhere)  # the reliance pass still ran


def test_the_transcript_is_not_read_for_a_session_that_is_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reliance_calls: list
) -> None:
    def no_read(*_a: object, **_k: object) -> list:
        raise AssertionError("the transcript was read")

    monkeypatch.setattr(session_tokens, "_poll_for_usage_turns", no_read)
    monkeypatch.setattr(session_tokens, "_write_row", no_read)
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(tmp_path)) is None


def test_a_session_with_no_cwd_is_judged_by_where_the_hook_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reliance_calls: list
) -> None:
    transcript = _transcript(tmp_path / "t.jsonl")
    monkeypatch.chdir(tmp_path)
    assert _stop(transcript, None) is None

    vault = _vault(tmp_path / "vault")
    monkeypatch.chdir(vault)
    assert _stop(transcript, None) is not None
    assert [r["scout_mode"] for r in _rows(vault)] == ["manual"]


def test_no_home_directory_means_not_counted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_home(*_a: object, **_k: object) -> paths.VaultChoice:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(paths, "resolve_vault", no_home)
    assert session_tokens._counted({"cwd": str(tmp_path)}) is False


def test_main_exits_zero_for_a_session_outside_every_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reliance_calls: list
) -> None:
    payload = {"session_id": "s1", "transcript_path": str(_transcript(tmp_path / "t.jsonl")), "cwd": str(tmp_path)}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert session_tokens.main() == 0
    assert not (_home() / "Scout" / ".scout-logs").exists()


# -- counted, as before ----------------------------------------------------------------


def test_a_scheduled_run_outside_every_vault_is_counted_in_the_default_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reliance_calls: list
) -> None:
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    elsewhere = tmp_path / "some-repo"
    elsewhere.mkdir()
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(elsewhere)) is not None
    [row] = _rows(_home() / "Scout")
    assert row["scout_mode"] == "morning-briefing" and row["num_turns"] == 2


def test_an_interactive_session_inside_a_vault_is_counted_as_manual(tmp_path: Path, reliance_calls: list) -> None:
    vault = _vault(tmp_path / "vault")
    nested = vault / "knowledge-base" / "projects"
    nested.mkdir(parents=True)
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(nested)) is not None
    [row] = _rows(vault)
    assert row["scout_mode"] == "manual" and row["cwd"] == str(nested) and row["num_turns"] == 2


def test_a_session_in_a_vault_reached_through_a_symlink_is_counted(tmp_path: Path, reliance_calls: list) -> None:
    vault = _vault(tmp_path / "real" / "vault")
    (vault / "notes").mkdir()
    link = tmp_path / "linked-vault"
    link.symlink_to(vault, target_is_directory=True)
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(link / "notes")) is not None
    [row] = _rows(vault)
    assert row["scout_mode"] == "manual" and row["cwd"] == str(link / "notes")


def test_an_interactive_session_in_the_default_vault_itself_is_counted(tmp_path: Path, reliance_calls: list) -> None:
    default = _vault(_home() / "Scout")
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(default)) is not None
    assert [r["scout_mode"] for r in _rows(default)] == ["manual"]


def test_a_session_whose_vault_is_named_by_scout_data_dir_is_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reliance_calls: list
) -> None:
    vault = _vault(tmp_path / "named")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    elsewhere = tmp_path / "some-repo"
    elsewhere.mkdir()
    assert _stop(_transcript(tmp_path / "t.jsonl"), str(elsewhere)) is not None
    assert [r["scout_mode"] for r in _rows(vault)] == ["manual"]


def test_a_run_named_by_its_prompt_inside_a_vault_is_counted_with_its_mode(
    tmp_path: Path, reliance_calls: list
) -> None:
    vault = _vault(tmp_path / "vault")
    transcript = _transcript(tmp_path / "t.jsonl")
    prompt = {"type": "user", "message": {"role": "user", "content": "Your run mode is `morning-briefing`."}}
    transcript.write_text(json.dumps(prompt) + "\n" + transcript.read_text(encoding="utf-8"), encoding="utf-8")
    assert _stop(transcript, str(vault)) is not None
    assert [r["scout_mode"] for r in _rows(vault)] == ["morning-briefing"]
