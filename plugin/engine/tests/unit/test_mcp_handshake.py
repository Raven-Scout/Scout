"""The MCP server's engine-version handshake (#946): match, mismatch and unreadable, at startup and in the doctor."""

from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
from typing import Any

import pytest

from scout import mcp_handshake as mh


def _vault(tmp_path: Path, version: str | None = "1.2.3", body: str | None = None) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir(exist_ok=True)
    text = body if body is not None else (f"plugin:\n  version_at_last_update: {version}\n" if version else "x: 1\n")
    (vault / "scout-config.yaml").write_text(text, encoding="utf-8")
    return vault


# ----- the handshake --------------------------------------------------------------------------------------------------


def test_match(tmp_path: Path) -> None:
    shake = mh.handshake(_vault(tmp_path), "1.2.3")
    assert (shake.status, shake.vault_version, shake.fix()) == ("match", "1.2.3", "")
    assert shake.summary() == "engine 1.2.3, the same as the vault's"


def test_a_leading_v_or_build_metadata_still_matches(tmp_path: Path) -> None:
    assert mh.handshake(_vault(tmp_path, "v1.2.3"), "1.2.3").status == "match"
    assert mh.handshake(_vault(tmp_path, "1.2.3"), "1.2.3+dev").status == "match"
    assert mh.handshake(_vault(tmp_path, "abc"), "abd").status == "mismatch"


def test_a_release_candidate_is_not_its_final_release(tmp_path: Path) -> None:
    """Deliberate: the release branch can change after an RC, so an RC server and a final vault are a mismatch."""
    assert not mh._same_version("0.18.35", "0.18.35-rc.1")
    assert mh._same_version("0.18.35-rc.1", "v0.18.35-rc.1")
    assert mh._older("0.18.35-rc.1", "0.18.35") and mh._older("0.18.35-rc.1", "0.18.35-rc.2")
    shake = mh.handshake(_vault(tmp_path, "0.18.35"), "0.18.35-rc.1")
    assert shake.status == "mismatch" and "install engine 0.18.35 in the server's environment" in shake.fix()


def test_an_older_server_is_told_to_install_the_vaults_engine(tmp_path: Path) -> None:
    shake = mh.handshake(_vault(tmp_path, "1.3.0"), "1.2.9")
    assert shake.status == "mismatch"
    assert "install engine 1.3.0 in the server's environment" in shake.fix()
    assert "SCOUT_REF=v1.3.0" in shake.fix()
    assert shake.summary().startswith("engine 1.2.9, but the vault's is 1.3.0: install")


def test_a_newer_server_is_told_to_upgrade_the_vault(tmp_path: Path) -> None:
    shake = mh.handshake(_vault(tmp_path, "1.2.0"), "1.10.0")
    assert shake.status == "mismatch"
    assert shake.fix().startswith("upgrade the vault to engine 1.10.0 (`scoutctl bootstrap upgrade`)")


def test_server_version_defaults_to_this_engine(tmp_path: Path) -> None:
    from scout import __version__

    assert mh.handshake(_vault(tmp_path, __version__)).status == "match"


@pytest.mark.parametrize(
    ("body", "why"),
    [
        (None, "is missing"),
        ("plugin: [\n", "isn't valid YAML"),
        ("x: 1\n", "has no plugin.version_at_last_update"),
        ("plugin:\n  version_at_last_update: ''\n", "has no plugin.version_at_last_update"),
        ("- a list\n", "has no plugin.version_at_last_update"),
    ],
)
def test_unknown_when_the_vaults_version_cant_be_read(tmp_path: Path, body: str | None, why: str) -> None:
    vault = tmp_path / "vault"
    vault.mkdir()
    if body is not None:
        (vault / "scout-config.yaml").write_text(body, encoding="utf-8")
    shake = mh.handshake(vault, "1.2.3")
    assert shake.status == "unknown" and shake.vault_version is None and why in shake.reason
    assert shake.fix() == "" and "the vault's engine version is unknown" in shake.summary()


def test_an_unreadable_config_is_unknown(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    (vault / "scout-config.yaml").write_bytes(b"\xff\xfe")
    assert "can't be read" in mh.handshake(vault, "1.2.3").reason


# ----- the status file and the doctor --------------------------------------------------------------------------------


def _status(home: Path, vault: Path, engine: str, *, port: int = 8765, pid: int | None = None) -> Path:
    shake = mh.handshake(vault, engine)
    path, why = mh.write_status(home, vault=vault, port=port, result=shake, pid=pid, now=dt.datetime(2026, 1, 1))
    assert path is not None and why == ""
    return path


def test_write_status_records_what_the_server_found(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    path = _status(tmp_path / "home", vault, "1.2.0", port=9000)
    doc = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "mcp-server-9000.json" and path.parent == tmp_path / "home" / ".local" / "state" / "scout"
    assert doc["engine_version"] == "1.2.0" and doc["vault_engine_version"] == "1.2.3"
    assert doc["status"] == "mismatch" and doc["pid"] == os.getpid() and doc["port"] == 9000
    assert doc["vault"] == str(vault) and doc["schema_version"] == mh.STATUS_SCHEMA_VERSION


def test_write_status_never_raises(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / ".local").write_text("a file where a folder goes", encoding="utf-8")
    path, why = mh.write_status(home, vault=_vault(tmp_path), port=1, result=mh.Handshake("match", "1", "1"))
    assert path is None and "can't write" in why


def test_doctor_is_silent_without_a_server(tmp_path: Path) -> None:
    assert mh.doctor_check(home=tmp_path / "home", vault=_vault(tmp_path)) == ([], [])


def test_doctor_is_silent_when_engines_match(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "1.2.3")
    assert mh.doctor_check(home=home, vault=vault) == ([], [])


def test_doctor_warns_on_a_mismatch_with_the_fix(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "1.2.3")
    (vault / "scout-config.yaml").write_text("plugin:\n  version_at_last_update: 1.3.0\n", encoding="utf-8")
    warnings, notes = mh.doctor_check(home=home, vault=vault)  # the vault was upgraded after the server started
    assert notes == [] and len(warnings) == 1
    assert warnings[0].startswith("the MCP server on port 8765 runs engine 1.2.3 but the vault's is 1.3.0: install")


def test_doctor_notes_a_vault_version_it_cant_read(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "1.2.3")
    (vault / "scout-config.yaml").write_text("x: 1\n", encoding="utf-8")
    warnings, notes = mh.doctor_check(home=home, vault=vault)
    assert warnings == [] and "can't compare it with the vault's" in notes[0]


def test_doctor_skips_a_stopped_server_and_another_vaults(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "0.0.1")
    assert mh.doctor_check(home=home, vault=vault, alive=lambda _pid: False) == ([], [])
    other = tmp_path / "other"
    other.mkdir()
    assert mh.doctor_check(home=home, vault=other) == ([], [])


@pytest.mark.parametrize(
    ("doc", "why"),
    [
        ("{not json", "can't read its status file"),
        (json.dumps({"schema_version": 99}), "isn't one this engine reads"),
        (json.dumps([1]), "isn't one this engine reads"),
        (json.dumps({"schema_version": 1, "pid": "x", "vault": "/v", "engine_version": "1"}), "missing fields"),
    ],
)
def test_doctor_notes_an_unreadable_status_file(tmp_path: Path, doc: str, why: str) -> None:
    home = tmp_path / "home"
    target = mh.status_path(home, 1)
    target.parent.mkdir(parents=True)
    target.write_text(doc, encoding="utf-8")
    warnings, notes = mh.doctor_check(home=home, vault=_vault(tmp_path))
    assert warnings == [] and len(notes) == 1 and why in notes[0]


def test_doctor_without_a_port_names_the_server_plainly(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    path = _status(home, vault, "9.9.9")
    doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    del doc["port"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    warnings, _ = mh.doctor_check(home=home, vault=vault)
    assert warnings[0].startswith("the MCP server runs engine 9.9.9") and "bootstrap upgrade" in warnings[0]


def test_doctor_survives_a_state_folder_it_cant_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: Path, pattern: str) -> Any:
        raise PermissionError(pattern)

    monkeypatch.setattr(Path, "glob", broken)
    assert mh.doctor_check(home=tmp_path / "home", vault=tmp_path) == ([], [])


def test_paths_that_cant_be_resolved_compare_as_given(monkeypatch: pytest.MonkeyPatch) -> None:
    def loop(_p: Any) -> Path:
        raise RuntimeError("symlink loop")

    monkeypatch.setattr(mh.paths, "resolve_path", loop)
    assert mh._same(Path("/a"), Path("/a")) and not mh._same(Path("/a"), Path("/b"))


def test_a_vault_path_holding_a_nul_doesnt_crash_the_doctor(tmp_path: Path) -> None:
    home = tmp_path / "home"  # a temp HOME: never the real ~/.local/state/scout
    target = mh.status_path(home, 9999)
    target.parent.mkdir(parents=True)
    doc = {"schema_version": 1, "pid": os.getpid(), "vault": "/a\u0000b", "engine_version": "1"}
    target.write_text(json.dumps(doc), encoding="utf-8")
    assert mh.doctor_check(home=home, vault=_vault(tmp_path)) == ([], [])


def test_run_doctor_survives_a_handshake_bug(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import bootstrap_doctor

    def boom(**_kw: Any) -> Any:
        raise ValueError("embedded null byte")

    monkeypatch.setattr(mh, "doctor_check", boom)
    report = bootstrap_doctor.run_doctor(vault=_vault(tmp_path), check_jobs=False, home=tmp_path / "home")
    assert "MCP server: could not compare its engine with the vault's: embedded null byte" in report.notes


def test_remove_status_removes_only_its_own_record(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    mh.remove_status(home, 1)  # nothing there: no error
    mine = _status(home, vault, "1.2.3", port=1)
    mh.remove_status(home, 1)
    assert not mine.exists()
    theirs = _status(home, vault, "1.2.3", port=2, pid=os.getpid() + 1)
    mh.remove_status(home, 2)  # another process wrote it since: keep it
    assert theirs.exists()
    mh.remove_status(home, 2, pid=os.getpid() + 1)
    assert not theirs.exists()
    theirs.write_text("{not json", encoding="utf-8")
    mh.remove_status(home, 2)
    assert theirs.exists()


def test_uninstall_removes_the_status_file(tmp_path: Path) -> None:
    import subprocess

    script = Path(mh.__file__).resolve().parent.parent / "deploy" / "mcp" / "mac-setup.sh"
    home = tmp_path / "home"
    record = mh.status_path(home, 9999)
    record.parent.mkdir(parents=True)
    record.write_text("{}", encoding="utf-8")
    other = mh.status_path(home, 8765)
    other.write_text("{}", encoding="utf-8")
    env = {"HOME": str(home), "PATH": os.environ["PATH"], "LAUNCHCTL": "true", "SCOUT_MCP_PORT": "9999"}
    subprocess.run(["sh", str(script), "--uninstall"], env=env, check=True, capture_output=True, timeout=30)
    assert not record.exists() and other.exists()  # only its own port's


@pytest.mark.parametrize(("refused", "loads"), [(0, True), (3, True), (99, False)])
def test_an_update_waits_for_the_old_server_to_stop(tmp_path: Path, refused: int, loads: bool) -> None:
    """launchd refuses the new job while the old one shuts down; giving up at once left no server running."""
    import re
    import subprocess

    script = Path(mh.__file__).resolve().parent.parent / "deploy" / "mcp" / "mac-setup.sh"
    found = re.search(r"^load_job\(\) \{\n.*?^\}\n(?=load_job$)", script.read_text(encoding="utf-8"), re.M | re.S)
    assert found is not None
    calls = tmp_path / "calls"
    fake = tmp_path / "launchctl"
    fake.write_text(
        f'#!/bin/sh\necho "$1" >> "{calls}"\n[ "$1" = bootout ] && exit 0\n'
        f'[ "$(grep -c bootstrap "{calls}")" -gt {refused} ] && exit 0\n'
        'echo "Bootstrap failed: 5: Input/output error" >&2\nexit 5\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    run = f"set -eu\nsleep() {{ :; }}\n{found.group()}load_job\necho loaded\n"
    env = {"PATH": os.environ["PATH"], "launchctl": str(fake), "domain": "gui/501", "label": "x", "plist": "/x.plist"}
    done = subprocess.run(["sh", "-c", run], env=env, capture_output=True, text=True, timeout=30)
    assert (done.returncode == 0, "loaded" in done.stdout) == (loads, loads)
    assert calls.read_text(encoding="utf-8").split() == ["bootout"] + ["bootstrap"] * min(refused + 1, 30)
    assert ("Input/output error" in done.stderr and "Start it with" in done.stderr) is not loads


@pytest.mark.parametrize("pid", [0, -1, True, False, "1", None, 1.0])
def test_only_a_positive_int_is_a_pid(pid: object) -> None:
    assert not mh._pid_alive(pid)


def test_pid_alive() -> None:
    assert mh._pid_alive(os.getpid())
    assert not mh._pid_alive(2**22 + 12345)  # above macOS's and Linux's default pid ceilings
    assert not mh._pid_alive(2**70)  # OverflowError


def test_pid_alive_counts_someone_elses_process(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_pid: int, _sig: int) -> None:
        raise PermissionError

    monkeypatch.setattr(mh.os, "kill", denied)
    assert mh._pid_alive(1)


def test_run_doctor_carries_the_handshake(tmp_path: Path) -> None:
    from scout.scripts import bootstrap_doctor

    home, vault = tmp_path / "home", _vault(tmp_path, "1.3.0")
    _status(home, vault, "1.2.0")
    report = bootstrap_doctor.run_doctor(vault=vault, check_jobs=False, home=home)
    assert any("the MCP server on port 8765 runs engine 1.2.0" in w for w in report.warnings)


# ----- scoutctl mcp serve --------------------------------------------------------------------------------------------


def test_mcp_serve_logs_and_records_the_handshake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    from scout import __version__
    from scout import mcp_server as ms
    from scout.cli import app

    vault = _vault(tmp_path, "0.0.1")

    status = mh.status_path(Path.home(), 9998)  # the per-test HOME (conftest), never the real one
    seen: list[dict[str, Any]] = []

    class FakeServer:
        server_address = ("127.0.0.1", 9998)

        def serve_forever(self) -> None:
            seen.append(json.loads(status.read_text(encoding="utf-8")))  # written before serving
            raise KeyboardInterrupt

        def server_close(self) -> None:
            pass

    monkeypatch.setattr(ms, "make_server", lambda *a, **k: FakeServer())
    env = {ms.TOKENS_ENV: f"duet {ms.token_hash('t')}"}
    result = CliRunner().invoke(app, ["mcp", "serve", "--repo", str(vault)], env=env)
    assert result.exit_code == 0, result.output
    assert f"scoutctl mcp serve: engine {__version__}, but the vault's is 0.0.1" in result.stderr
    assert seen[0]["status"] == "mismatch" and seen[0]["vault_engine_version"] == "0.0.1"
    assert not status.exists()  # a clean stop takes its record with it

    monkeypatch.setattr(mh, "write_status", lambda *a, **k: (None, "can't write x (OSError)"))
    result = CliRunner().invoke(app, ["mcp", "serve", "--repo", str(vault)], env=env)
    assert "can't write x (OSError), so `scoutctl bootstrap doctor` can't check this server" in result.stderr


# ----- scoutctl mcp status -------------------------------------------------------------------------------------------


def test_running_servers_lists_every_vaults_server_by_port(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    _status(home, vault, "1.2.3", port=10000)
    _status(home, other, "1.0.0", port=9000)
    _status(home, vault, "1.2.0", port=9500)
    report = mh.running_servers(home)
    assert (report["schema_version"], report["notes"]) == (1, [])
    assert [(s["port"], s["engine_check"]) for s in report["servers"]] == [
        (9000, "unknown"),
        (9500, "mismatch"),
        (10000, "match"),
    ]
    unknown, mismatch, match = report["servers"]
    assert unknown["vault_engine_version"] is None and "is missing" in unknown["reason"] and unknown["fix"] == ""
    assert "install engine 1.2.3" in mismatch["fix"]
    assert match == {
        "port": 10000,
        "pid": os.getpid(),
        "vault": str(vault),
        "started_at": "2026-01-01T00:00:00",
        "engine_version": "1.2.3",
        "vault_engine_version": "1.2.3",
        "engine_check": "match",
        "reason": "",
        "fix": "",
    }


def test_running_servers_compares_with_the_vault_as_it_is_now(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "1.2.3")  # a match when it started
    (vault / "scout-config.yaml").write_text("plugin:\n  version_at_last_update: 1.3.0\n", encoding="utf-8")
    server = mh.running_servers(home)["servers"][0]
    assert (server["engine_check"], server["vault_engine_version"]) == ("mismatch", "1.3.0")


def test_running_servers_skips_files_left_by_stopped_servers(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    left = _status(home, vault, "1.2.3", port=1, pid=2**22 + 12345)  # above the default pid ceilings: never alive
    _status(home, vault, "1.2.3", port=2)
    report = mh.running_servers(home)
    assert [s["port"] for s in report["servers"]] == [2] and report["notes"] == []
    assert left.exists()  # it only reads


def test_running_servers_shows_no_other_field_of_a_status_file(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    path = _status(home, vault, "1.2.3")
    doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    doc |= {"token": "s3cret", "port": "s3cret", "started_at": {"token": "s3cret"}}
    path.write_text(json.dumps(doc), encoding="utf-8")
    report = mh.running_servers(home)
    assert len(report["servers"]) == 1 and report["servers"][0]["port"] is None
    assert "s3cret" not in json.dumps(report) + mh.running_text(report)


def test_running_servers_notes_a_damaged_file_and_lists_the_rest(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    _status(home, vault, "1.2.3", port=2)
    mh.status_path(home, 1).write_text("{not json", encoding="utf-8")
    report = mh.running_servers(home)
    assert [s["port"] for s in report["servers"]] == [2]
    assert len(report["notes"]) == 1 and "can't read its status file" in report["notes"][0]
    assert report["notes"][0] in mh.running_text(report)


def test_running_servers_ignores_a_file_removed_while_it_looks(tmp_path: Path) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path)
    path = _status(home, vault, "1.2.3")
    path.unlink()
    path.symlink_to(tmp_path / "gone")  # listed by the glob, gone when it is read
    assert mh.running_servers(home) == {"schema_version": 1, "servers": [], "notes": []}


@pytest.mark.parametrize("served", ["/a\u0000b", None])
def test_running_servers_survives_a_vault_it_cant_read(tmp_path: Path, served: str | None) -> None:
    home, vault = tmp_path / "home", _vault(tmp_path, body="when: 2026-13-45\n")  # a date YAML can't make
    path = _status(home, vault, "1.2.3")
    if served is not None:
        doc = json.loads(path.read_text(encoding="utf-8")) | {"vault": served}
        path.write_text(json.dumps(doc), encoding="utf-8")
    server = mh.running_servers(home)["servers"][0]
    assert server["engine_check"] == "unknown" and "can't be read (ValueError)" in server["reason"]


def test_mcp_status_command(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from scout.cli import app

    empty = CliRunner().invoke(app, ["mcp", "status", "--json"])  # the per-test HOME (conftest), never the real one
    assert empty.exit_code == 0, empty.output
    assert json.loads(empty.stdout) == {"schema_version": 1, "servers": [], "notes": []}
    assert "No running MCP server found" in CliRunner().invoke(app, ["mcp", "status"]).stdout

    vault = _vault(tmp_path, "1.3.0")
    _status(Path.home(), vault, "1.2.0", port=9997)
    shown = CliRunner().invoke(app, ["mcp", "status", "--json"])
    assert json.loads(shown.stdout) == mh.running_servers(Path.home())
    text = CliRunner().invoke(app, ["mcp", "status"]).stdout
    assert f"port 9997: {vault} (pid {os.getpid()}, since 2026-01-01T00:00:00)" in text
    assert "engine 1.2.0, but the vault's is 1.3.0: install engine 1.3.0" in text
