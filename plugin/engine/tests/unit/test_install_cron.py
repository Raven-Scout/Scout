"""Unit tests for engine/scout/scripts/install_cron.py.

Tests use FakeCrontab — a stand-in for the real `crontab` binary that
captures invocations so we can assert atomic-rewrite behavior without
mutating the developer's actual crontab.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.scripts import install_cron as cron_mod


def _bytes(text: str) -> bytes:
    return text.encode("utf-8", "surrogateescape")


class FakeCrontab:
    """In-memory crontab simulator. Replace `crontab -l` and `crontab <file>`."""

    def __init__(self, initial: str = "") -> None:
        self.content = initial
        self.apply_calls: list[str] = []
        self.fail_next_apply = False
        self.list_failure: str | None = None  # `crontab -l` exits 1 with this message instead

    def list(self) -> tuple[int, str, str]:
        if self.list_failure is not None:
            return (1, "", self.list_failure)
        if self.content:
            return (0, self.content, "")
        return (1, "", "no crontab for user\n")

    def apply(self, file_path: str) -> tuple[int, str, str]:
        applied = Path(file_path).read_bytes().decode("utf-8", "surrogateescape")
        self.apply_calls.append(applied)
        if self.fail_next_apply:
            return (1, "", "fake apply failure\n")
        self.content = applied
        return (0, "", "")


@pytest.fixture
def fake(monkeypatch):
    fc = FakeCrontab()

    def fake_run(args, **_kwargs):
        from subprocess import CompletedProcess

        if args[:2] == ["crontab", "-l"]:
            rc, out, err = fc.list()
            return CompletedProcess(args, rc, stdout=_bytes(out), stderr=_bytes(err))
        if args[0] == "crontab" and len(args) == 2:
            rc, out, err = fc.apply(args[1])
            return CompletedProcess(args, rc, stdout=_bytes(out), stderr=_bytes(err))
        raise AssertionError(f"unexpected subprocess call: {args}")

    monkeypatch.setattr(cron_mod.subprocess, "run", fake_run)
    return fc


def test_install_into_empty_crontab(fake, tmp_path):
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert "# >>> scout-managed >>>" in fake.content
    assert "# <<< scout-managed <<<" in fake.content
    assert "scoutctl schedule tick" in fake.content
    assert "heartbeat.sh" in fake.content
    assert str(tmp_path) in fake.content  # __USER_HOME__ replaced
    assert "__SCOUTCTL_BIN__" not in fake.content  # placeholder substituted


def test_install_uses_resolver_for_scoutctl_path(fake, tmp_path):
    """Rendered crontab references the scoutctl returned by resolve_scoutctl_bin()."""
    from scout.scripts.install_schedule_plist import resolve_scoutctl_bin

    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert f"{resolve_scoutctl_bin()} schedule tick" in fake.content


def _managed_lines(content: str) -> list[str]:
    lines = content.splitlines()
    return lines[lines.index(cron_mod.BLOCK_OPEN) + 1 : lines.index(cron_mod.BLOCK_CLOSE)]


def test_install_renders_vault_into_env_and_paths(fake, tmp_path):
    """#271: like the launchd plists (E6), the cron block sets SCOUT_DATA_DIR and
    points the heartbeat and log paths at the bootstrapped vault, not ~/Scout."""
    vault = tmp_path / "vaults" / "MyScout"
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path, vault=vault)
    lines = _managed_lines(fake.content)
    assert f"SCOUT_DATA_DIR={vault}" in lines
    tick = next(line for line in lines if "schedule tick" in line)
    beat = next(line for line in lines if "heartbeat.sh" in line)
    assert tick.endswith(f">> {vault}/.scout-logs/cron.log 2>&1")
    assert beat.split()[5] == f"{vault}/scripts/heartbeat.sh"
    assert f"{tmp_path}/Scout" not in fake.content
    assert "__SCOUT_DIR__" not in fake.content


def test_install_vault_defaults_to_home_scout(fake, tmp_path):
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert f"SCOUT_DATA_DIR={tmp_path / 'Scout'}" in _managed_lines(fake.content)


def test_install_quotes_a_vault_path_cron_would_split(fake, tmp_path):
    """A space splits a cron command into words, and an unescaped % ends the
    command (cron turns it into a newline). The env line takes the raw value."""
    vault = tmp_path / "My Vault 100%"
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path, vault=vault)
    lines = _managed_lines(fake.content)
    assert f"SCOUT_DATA_DIR={vault}" in lines
    beat = next(line for line in lines if "heartbeat.sh" in line)
    assert f"'{tmp_path}/My Vault 100\\%/scripts/heartbeat.sh'" in beat
    tick = next(line for line in lines if "schedule tick" in line)
    assert tick.split()[5].endswith("/scoutctl")  # the doctor reads the binary from field 6


def test_install_replaces_existing_managed_block(fake, tmp_path):
    fake.content = (
        "# user's own line\n"
        "0 * * * * /something/else\n"
        "# >>> scout-managed >>>\n"
        "*/99 * * * * old-stale-line\n"
        "# <<< scout-managed <<<\n"
        "# trailing user line\n"
    )
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    # User lines preserved
    assert "# user's own line" in fake.content
    assert "0 * * * * /something/else" in fake.content
    assert "# trailing user line" in fake.content
    # Old block gone
    assert "old-stale-line" not in fake.content
    # New block present
    assert "scoutctl schedule tick" in fake.content


def test_install_atomic_failure_preserves_original(fake, tmp_path):
    fake.content = "# user line\n"
    fake.fail_next_apply = True
    with pytest.raises(cron_mod.CrontabApplyError):
        cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    # crontab still equals original — atomic temp-file approach kept user safe
    assert fake.content == "# user line\n"


def test_install_writes_backup_of_previous_crontab(fake, tmp_path):
    fake.content = "0 * * * * /old/job\n"
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    backups = list(tmp_path.glob(".crontab.scout-bak.*"))
    assert len(backups) == 1
    assert "/old/job" in backups[0].read_text()


def test_uninstall_removes_managed_block(fake, tmp_path):
    fake.content = "# user line\n# >>> scout-managed >>>\n*/5 * * * * scoutctl schedule tick\n# <<< scout-managed <<<\n"
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    assert "# >>> scout-managed >>>" not in fake.content
    assert "# user line" in fake.content


def test_uninstall_silent_when_no_block(fake, tmp_path):
    fake.content = "# user line\n"
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content == "# user line\n"


def test_install_when_crontab_is_only_managed_block(fake, tmp_path):
    """If the user's crontab is only the managed block, install replaces cleanly with no leading blank."""
    fake.content = "# >>> scout-managed >>>\n*/99 * * * * old-content\n# <<< scout-managed <<<\n"
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    # No leading blank line
    assert not fake.content.startswith("\n")
    assert fake.content.startswith("# >>> scout-managed >>>")
    assert "old-content" not in fake.content
    assert "scoutctl schedule tick" in fake.content


def test_install_with_corrupt_unclosed_block(fake, tmp_path):
    """Open marker without close — strip leaves it alone (no truncation)."""
    fake.content = "# user line A\n# >>> scout-managed >>>\n*/5 * * * * orphaned-line\n# user line B\n"
    # Should still apply: install adds a fresh block at the end while leaving
    # the corrupt block in place. User has to clean up manually.
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert "# user line A" in fake.content
    assert "# user line B" in fake.content
    # Both the corrupt orphaned line AND the fresh block should be present
    assert "orphaned-line" in fake.content
    assert "scoutctl schedule tick" in fake.content


def test_uninstall_writes_backup(fake, tmp_path):
    """uninstall_cron also writes a backup of the prior crontab."""
    fake.content = "# user line\n# >>> scout-managed >>>\n*/5 * * * * scoutctl schedule tick\n# <<< scout-managed <<<\n"
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    backups = list(tmp_path.glob(".crontab.scout-bak.*"))
    assert len(backups) == 1
    assert "scoutctl schedule tick" in backups[0].read_text()


@pytest.mark.parametrize("call", [cron_mod.install_cron, cron_mod.uninstall_cron])
def test_a_machine_without_crontab_gets_the_fix_not_an_errno(monkeypatch, tmp_path, call):
    def missing(args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "crontab")

    monkeypatch.setattr(cron_mod.subprocess, "run", missing)
    with pytest.raises(cron_mod.CrontabApplyError, match="sudo apt install cron"):
        call(home=tmp_path)


# --- a crontab that can't be read is never replaced ------------------------------------------


@pytest.mark.parametrize("call", [cron_mod.install_cron, cron_mod.uninstall_cron])
@pytest.mark.parametrize(
    "message",
    [
        "You (alex) are not allowed to use this program (crontab)\nSee crontab(1) for more information\n",
        "/var/spool/cron/crontabs/: Permission denied\n",
        "",
    ],
)
def test_an_unreadable_crontab_is_left_alone(fake, tmp_path, call, message):
    """Every failure of `crontab -l` exits 1; only "no crontab for alex" means the table is empty."""
    fake.content = "0 * * * * /my/backup.sh\n"
    fake.list_failure = message
    with pytest.raises(cron_mod.CrontabApplyError, match="could not read your crontab, so it was left as it is") as err:
        call(home=tmp_path, backup_dir=tmp_path)
    assert (" ".join(message.split()) or "no output") in str(err.value)
    assert fake.apply_calls == []
    assert list(tmp_path.glob(".crontab.scout-bak.*")) == []


@pytest.mark.parametrize(
    "message",
    [
        "no crontab for alex\n",  # Vixie cron, cronie, systemd-cron
        "crontab: no crontab for alex\n",  # macOS, FreeBSD
        "crontab: can't open 'alex': No such file or directory\n",  # BusyBox
    ],
)
def test_no_crontab_yet_installs_and_writes_no_backup(fake, tmp_path, message):
    fake.list_failure = message
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content.startswith(cron_mod.BLOCK_OPEN)
    assert list(tmp_path.glob(".crontab.scout-bak.*")) == []


def test_crontab_is_asked_in_english(monkeypatch, tmp_path):
    """ "no crontab for alex" is translated on some systems, and is matched in English."""
    from subprocess import CompletedProcess

    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    seen: list[str] = []

    def run(args, *, env, **_kwargs):
        seen.append(env["LC_ALL"])
        return CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(cron_mod.subprocess, "run", run)
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert seen == ["C", "C"]


def test_the_users_own_bytes_come_back_unchanged(fake, tmp_path):
    """Not UTF-8, a carriage return, and separators that str.splitlines() would break a line at."""
    mine = "# caf\udce9\n0 1 * * * /bin/a\r\n0 2 * * * /bin/b '\x0c\u2028x'\n"
    fake.content = mine
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content.startswith(mine + cron_mod.BLOCK_OPEN)
    (backup,) = tmp_path.glob(".crontab.scout-bak.*")
    assert backup.read_bytes() == _bytes(mine)
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content == mine


def test_the_backup_is_there_before_the_crontab_is_replaced(fake, tmp_path, monkeypatch):
    fake.content = "0 * * * * /old/job\n"
    at_apply: list[int] = []
    real = cron_mod._apply_crontab
    monkeypatch.setattr(
        cron_mod,
        "_apply_crontab",
        lambda content: (at_apply.append(len(list(tmp_path.glob(".crontab.scout-bak.*")))), real(content)),
    )
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert at_apply == [1]


# --- a managed block that lost a marker ------------------------------------------------------

# The block as versions before #271 wrote it: no SCOUT_DATA_DIR line.
OLD_BLOCK = """\
# >>> scout-managed >>>
# Lines between these markers are managed by `scoutctl schedule install-cron`.
# Do not edit by hand — your changes will be lost on the next /scout-update.
SHELL=/bin/bash
PATH=/home/alex/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin
*/5 * * * * /home/alex/scout-plugin/.venv/bin/scoutctl schedule tick >> /home/alex/Scout/.scout-logs/cron.log 2>&1
*/30 * * * * /home/alex/Scout/scripts/heartbeat.sh >> /home/alex/Scout/.scout-logs/cron.log 2>&1
# <<< scout-managed <<<
"""
BEFORE = "MAILTO=alex@example.com\n0 1 * * * /mine/before\n"
AFTER = "SHELL=/bin/zsh\n0 2 * * * /mine/after\n"


def _current_block(tmp_path: Path) -> str:
    return cron_mod._render_block(tmp_path, tmp_path / "Vault 100%")


@pytest.mark.parametrize("marker", [cron_mod.BLOCK_OPEN, cron_mod.BLOCK_CLOSE])
@pytest.mark.parametrize("which", ["current", "old"])
def test_a_block_that_lost_a_marker_is_replaced_not_doubled(fake, tmp_path, marker, which):
    block = _current_block(tmp_path) if which == "current" else OLD_BLOCK
    fake.content = BEFORE + block.replace(marker + "\n", "") + AFTER
    for _ in range(2):
        cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
        assert fake.content.startswith(BEFORE + AFTER + cron_mod.BLOCK_OPEN)
        assert fake.content.count("schedule tick >>") == 1
        assert fake.content.count("heartbeat.sh") == 1
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content == BEFORE + AFTER


def test_the_doubled_block_an_older_version_left_is_repaired(fake, tmp_path):
    """Installing over a block without its end marker used to add a second block, and the next install then
    removed everything between the two, the user's jobs included."""
    fake.content = OLD_BLOCK.replace(cron_mod.BLOCK_CLOSE + "\n", "") + AFTER + OLD_BLOCK
    cron_mod.install_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content.startswith(AFTER + cron_mod.BLOCK_OPEN)
    assert fake.content.count("schedule tick >>") == 1


def test_an_unclosed_block_with_an_edited_line_keeps_it(fake, tmp_path):
    """Only lines Scout writes are taken to be Scout's; the edited one and what follows stay."""
    mine = "*/7 * * * * /mine/in-the-block\n"
    fake.content = "\n".join([cron_mod.BLOCK_OPEN, "SHELL=/bin/bash", mine]) + AFTER
    cron_mod.uninstall_cron(home=tmp_path, backup_dir=tmp_path)
    assert fake.content == mine + AFTER


# --- is a cron service running? ---


def _proc(tmp_path: Path, **pids: str) -> Path:
    proc = tmp_path / "proc"
    for pid, name in pids.items():
        (proc / pid.lstrip("p")).mkdir(parents=True)
        (proc / pid.lstrip("p") / "comm").write_text(f"{name}\n")
    return proc


def test_cron_service_running_reads_the_process_names(tmp_path: Path) -> None:
    from scout.scripts.install_cron import cron_service_running

    usr = tmp_path / "usr"
    assert cron_service_running(_proc(tmp_path / "a", p1="init", p7="cron"), usr) is True
    assert cron_service_running(_proc(tmp_path / "b", p1="systemd", p7="crond"), usr) is True
    assert cron_service_running(_proc(tmp_path / "c", p1="init", p7="bash"), usr) is False


def test_cron_service_running_skips_a_process_that_ended(tmp_path: Path) -> None:
    from scout.scripts.install_cron import cron_service_running

    proc = _proc(tmp_path / "a", p1="init", p9="cron")
    (proc / "5").mkdir()  # listed, and gone before its name was read
    assert cron_service_running(proc, tmp_path / "usr") is True


def test_cron_service_running_is_unknown_when_it_cannot_see(tmp_path: Path) -> None:
    from scout.scripts.install_cron import cron_service_running

    hidden = _proc(tmp_path / "a", p7="bash")  # /proc mounted so that only one's own processes show
    assert cron_service_running(hidden, tmp_path / "usr") is None
    generator = tmp_path / "usr/lib/systemd/system-generators/systemd-crontab-generator"
    generator.parent.mkdir(parents=True)
    generator.touch()
    assert cron_service_running(_proc(tmp_path / "b", p1="systemd"), tmp_path / "usr") is None
