"""The per-process parse cache behind ``scout.config`` (#925).

``load_config`` used to parse the packaged defaults and the vault's
scout-config.yaml with the pure-Python YAML loader on every call, and one
command calls it many times. Each file is now parsed once per process while
its stat key stays the same, and a file touched in the last two seconds is
never cached, so a rewrite is always seen.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from scout import config
from scout.errors import ConfigError

# A stand-in for the two-second racy window, so a test waits milliseconds for a file to settle.
SHORT_WINDOW_NS = 20_000_000
SETTLE_SECONDS = 0.08


@pytest.fixture(autouse=True)
def fresh_cache() -> None:
    config.clear_config_cache()


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every text ``scout.config`` hands to the YAML loader, in order."""
    seen: list[str] = []
    real = config.load_yaml

    def counting(text: str) -> object:
        seen.append(text)
        return real(text)

    monkeypatch.setattr(config, "load_yaml", counting)
    return seen


@pytest.fixture
def settle(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Shrink the racy window and return a wait that outlasts it."""
    monkeypatch.setattr(config, "_RACY_WINDOW_NS", SHORT_WINDOW_NS)
    return lambda: time.sleep(SETTLE_SECONDS)


def _write(vault: Path, text: str) -> Path:
    path = vault / "scout-config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _vault_parses(parses: list[str], marker: str = "user:") -> int:
    return sum(1 for text in parses if text.startswith(marker))


def test_a_settled_config_is_parsed_once_per_process(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    loaded = [config.load_config(tmp_path) for _ in range(5)]
    assert all(cfg["user"]["timezone"] == "Europe/Prague" for cfg in loaded)
    assert loaded[0] == loaded[4]
    # Two files (the packaged defaults and the vault's), one parse each, for five loads.
    assert len(parses) == 2 and _vault_parses(parses) == 1


def test_user_value_and_load_config_share_the_parse(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\ntimezone: Asia/Tokyo\n")
    settle()
    assert config.user_value("timezone", tmp_path) == "Asia/Tokyo"
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    assert config.resolve_timezone(tmp_path).key == "Europe/Prague"
    assert _vault_parses(parses) == 1


def test_a_caller_cannot_change_what_the_next_caller_gets(tmp_path: Path, settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\nplan:\n  focus: [one, two]\n  nested: {deep: [1, 2]}\n")
    settle()
    first = config.load_config(tmp_path)
    pristine_globs = list(first["kb_lint"]["exclude_globs"])
    first["user"]["timezone"] = "Mars/Olympus"
    first["plan"]["focus"].append("three")
    first["plan"]["nested"]["deep"].clear()
    first["kb_lint"]["exclude_globs"].append("everything/**")  # a list from the packaged defaults
    first["budget"]["daily_usd"] = -1
    del first["thresholds"]
    raw = config._read_yaml(tmp_path / "scout-config.yaml")
    raw["plan"]["focus"].clear()
    raw.clear()

    second = config.load_config(tmp_path)
    assert second["user"]["timezone"] == "Europe/Prague"
    assert second["plan"] == {"focus": ["one", "two"], "nested": {"deep": [1, 2]}}
    assert second["kb_lint"]["exclude_globs"] == pristine_globs
    assert second["budget"]["daily_usd"] == 50 and "thresholds" in second
    assert config._read_yaml(tmp_path / "scout-config.yaml")["plan"]["focus"] == ["one", "two"]
    assert config._read_packaged_defaults()["kb_lint"]["exclude_globs"] == pristine_globs


def test_a_value_that_holds_itself_is_copied_too(tmp_path: Path, settle) -> None:
    # A cyclic alias, which the safe loader builds: the copy must not recurse forever, nor share the list.
    _write(tmp_path, "user: {}\nloop: &r [*r, kept]\n")
    settle()
    first = config.load_config(tmp_path)["loop"]
    assert first[0] is first and first[1] == "kept"
    first.append("added")
    second = config.load_config(tmp_path)["loop"]
    assert second is not first and second[0] is second and len(second) == 2


def test_the_environment_is_read_on_every_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    monkeypatch.setenv("SCOUT_USER_TIMEZONE", "Asia/Tokyo")
    assert config.load_config(tmp_path)["user"]["timezone"] == "Asia/Tokyo"
    monkeypatch.delenv("SCOUT_USER_TIMEZONE")
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"


# ----- a rewrite in the same process is always seen ---------------------------------------


def test_a_settled_config_rewritten_to_another_size_is_seen(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    _write(tmp_path, "user:\n  timezone: America/Los_Angeles\n")
    assert config.load_config(tmp_path)["user"]["timezone"] == "America/Los_Angeles"
    assert _vault_parses(parses) == 2


def test_a_settled_config_rewritten_to_the_same_size_is_seen(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    _write(tmp_path, "user:\n  timezone: Europe/Berlin\n")  # the same length, written in place
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"
    # Prague once; Berlin once or twice (once more if the first read came before it settled), never a third time.
    assert _vault_parses(parses) in (2, 3)


def test_a_settled_config_replaced_by_rename_is_seen(tmp_path: Path, settle) -> None:
    path = _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    old = path.stat()
    staged = tmp_path / "scout-config.yaml.tmp"
    staged.write_text("user:\n  timezone: Europe/Berlin\n", encoding="utf-8")
    os.utime(staged, ns=(old.st_atime_ns, old.st_mtime_ns))  # same size, same mtime: only ctime and inode differ
    os.replace(staged, path)
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"


@pytest.fixture
def unsettled(monkeypatch: pytest.MonkeyPatch) -> None:
    """A window no test outlasts, so "written within the window" does not depend on how fast the test runs."""
    monkeypatch.setattr(config, "_RACY_WINDOW_NS", 3_600 * 1_000_000_000)


def test_the_window_is_two_seconds() -> None:
    assert config._RACY_WINDOW_NS == 2_000_000_000


def test_a_config_just_written_is_not_cached(tmp_path: Path, parses: list[str], unsettled: None) -> None:
    # Tests and `scoutctl config set-…` rewrite the file and read it straight back, sometimes to the same
    # size within one filesystem timestamp tick: a file written within the window is parsed every time.
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    assert _vault_parses(parses) == 2
    for zone in ("Europe/Berlin", "Europe/Madrid", "Europe/Dublin", "Europe/Athens"):  # all one length
        _write(tmp_path, f"user:\n  timezone: {zone}\n")
        assert config.load_config(tmp_path)["user"]["timezone"] == zone


def test_a_backdated_config_is_not_cached_until_its_change_time_settles(
    tmp_path: Path, parses: list[str], unsettled: None
) -> None:
    # A test (or a restore from backup) can set mtime to anything, so an old mtime alone proves nothing:
    # the change time, which nothing can set, must be old too. Same size, same mtime, both times.
    path = _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    os.utime(path, (1_700_000_000, 1_700_000_000))
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    _write(tmp_path, "user:\n  timezone: Europe/Berlin\n")
    os.utime(path, (1_700_000_000, 1_700_000_000))
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"
    assert _vault_parses(parses) == 2


def test_a_config_that_appears_or_goes_is_seen(tmp_path: Path, settle) -> None:
    assert config.load_config(tmp_path)["user"]["timezone"] == ""
    path = _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    path.unlink()
    assert config.load_config(tmp_path)["user"]["timezone"] == ""
    assert config.user_value("user", tmp_path) is None


def test_two_vaults_do_not_share_a_parse(tmp_path: Path, settle) -> None:
    one, two = tmp_path / "one", tmp_path / "two"
    for vault, zone in ((one, "Europe/Prague"), (two, "Europe/Berlin")):
        vault.mkdir()
        _write(vault, f"user:\n  timezone: {zone}\n")
    settle()
    for _ in range(2):
        assert config.load_config(one)["user"]["timezone"] == "Europe/Prague"
        assert config.load_config(two)["user"]["timezone"] == "Europe/Berlin"


# ----- what does not load is never cached ----------------------------------------------------


def test_a_broken_config_fails_every_time_and_loads_once_fixed(
    tmp_path: Path, parses: list[str], capsys: pytest.CaptureFixture[str], settle
) -> None:
    path = _write(tmp_path, "user: [unclosed\n")
    settle()
    for _ in range(2):
        with pytest.raises(ConfigError, match="Invalid YAML"):
            config._read_yaml(path)
        assert config.load_config(tmp_path)["user"]["timezone"] == ""  # degrades to the defaults, and says so
    assert capsys.readouterr().err.count("ignoring unreadable scout-config.yaml") == 2
    assert _vault_parses(parses) == 4
    _write(tmp_path, "- not\n- a mapping\n")
    settle()
    for _ in range(2):
        with pytest.raises(ConfigError, match="must contain a YAML mapping"):
            config._read_yaml(path)
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"


def test_an_empty_config_is_an_empty_mapping_each_time(tmp_path: Path, settle) -> None:
    path = _write(tmp_path, "")
    settle()
    first = config._read_yaml(path)
    first["added"] = True
    assert config._read_yaml(path) == {}


@pytest.mark.parametrize("body", ["[]\n", "0\n", "''\n", "false\n", "- a\n", "just text\n"])
def test_a_config_that_is_not_a_mapping_is_reported_every_time(tmp_path: Path, body: str, settle) -> None:
    # `_read_yaml` takes a falsy top level ([], 0, '', false) as empty; config_load_problem names it. Neither is cached.
    path = _write(tmp_path, body)
    settle()
    for _ in range(2):
        if body in ("- a\n", "just text\n"):
            with pytest.raises(ConfigError, match="must contain a YAML mapping"):
                config._read_yaml(path)
        else:
            assert config._read_yaml(path) == {}
        assert config.config_load_problem(tmp_path) == "not a mapping"
        assert config.load_config(tmp_path)["user"]["timezone"] == ""


def test_config_load_problem_shares_the_parse_both_ways(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    assert config.config_load_problem(tmp_path) is None  # parses, and keeps the parse
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Prague"
    assert config.config_load_problem(tmp_path) is None
    assert _vault_parses(parses) == 1

    _write(tmp_path, "user: [unclosed\n")  # broken: reported at once, each time, with its line
    for _ in range(2):
        assert config.config_load_problem(tmp_path) == "ParserError at line 2"
    settle()
    assert config.config_load_problem(tmp_path) == "ParserError at line 2"

    _write(tmp_path, "user:\n  timezone: Europe/Berlin\n")  # fixed again, the same size as the first
    assert config.config_load_problem(tmp_path) is None
    assert config.load_config(tmp_path)["user"]["timezone"] == "Europe/Berlin"


def test_config_load_problem_for_a_missing_or_empty_file(tmp_path: Path, settle) -> None:
    assert config.config_load_problem(tmp_path) is None
    path = _write(tmp_path, "")
    settle()
    assert config.config_load_problem(tmp_path) is None and config._read_yaml(path) == {}
    path.write_bytes(b"\xff\xfe\x00bad")  # not text at all: what decodes isn't YAML
    assert config.config_load_problem(tmp_path) == "ReaderError"
    path.unlink()
    assert config.config_load_problem(tmp_path) is None


def test_clear_config_cache_forgets_every_parse(tmp_path: Path, parses: list[str], settle) -> None:
    _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    config.load_config(tmp_path)
    config.load_config(tmp_path)
    assert len(parses) == 2
    config.clear_config_cache()
    config.load_config(tmp_path)
    assert len(parses) == 4


# ----- the cache does not grow without end ---------------------------------------------------


def test_a_config_that_goes_away_is_forgotten(tmp_path: Path, settle) -> None:
    path = _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    config.load_config(tmp_path)
    assert str(path) in config._PARSED
    path.unlink()
    config.load_config(tmp_path)
    assert str(path) not in config._PARSED


def test_a_config_that_stops_loading_is_forgotten(tmp_path: Path, settle) -> None:
    path = _write(tmp_path, "user:\n  timezone: Europe/Prague\n")
    settle()
    config.load_config(tmp_path)
    assert str(path) in config._PARSED
    _write(tmp_path, "user: [unclosed\n")
    with pytest.raises(ConfigError):
        config._read_yaml(path)
    assert str(path) not in config._PARSED


def _many_vaults(root: Path, count: int) -> list[Path]:
    vaults = [root / f"v{i:03d}" for i in range(count)]
    for i, vault in enumerate(vaults):
        vault.mkdir()
        _write(vault, f"user:\n  name: n{i}\n")
    return vaults


def test_the_cache_keeps_a_bounded_number_of_files(tmp_path: Path, parses: list[str], settle) -> None:
    """A process that reads many vaults' configs (a server, the test suite) kept every parse for good."""
    vaults = _many_vaults(tmp_path, config._PARSED_MAX + 8)
    settle()
    for vault in vaults:
        assert config.load_config(vault)["user"]["name"] == f"n{int(vault.name[1:])}"
    assert len(config._PARSED) == config._PARSED_MAX
    before = _vault_parses(parses)
    config.load_config(vaults[-1])  # read last: still cached
    assert _vault_parses(parses) == before
    assert config.load_config(vaults[0])["user"]["name"] == "n0"  # dropped: parsed again, and right
    assert _vault_parses(parses) == before + 1


def test_a_file_still_in_use_is_not_the_one_dropped(tmp_path: Path, parses: list[str], settle) -> None:
    """The packaged defaults are read on every load, so no number of vaults pushes them out."""
    vaults = _many_vaults(tmp_path, 2 * config._PARSED_MAX)
    settle()
    for vault in vaults:
        config.load_config(vault)
    assert len(parses) == len(vaults) + 1  # each vault's file once, the defaults once


# ----- one command, one parse ----------------------------------------------------------------


def test_a_doctor_run_reads_each_config_file_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parses: list[str], settle
) -> None:
    from scout.scripts.bootstrap_doctor import run_doctor

    vault, home = tmp_path / "vault", tmp_path / "home"
    (vault / ".scout-state").mkdir(parents=True)
    home.mkdir()
    (vault / ".scout-state" / "schedule.yaml").write_text("schema_version: 1\nslots: {}\n", encoding="utf-8")
    _write(vault, "user:\n  name: Alex\nplugin:\n  version_at_last_setup: '0.4.0'\n  version_at_last_update: '0.4.0'\n")
    settle()
    asked: list[Path] = []
    real_read = config._read_yaml
    monkeypatch.setattr(config, "_read_yaml", lambda path: (asked.append(path), real_read(path))[1])
    run_doctor(vault=vault, check_jobs=False, home=home)
    # The doctor asks scout.config for the packaged defaults and the vault's file several times each
    # (load_config, user_value, config_load_problem); scout.config parses each once.
    assert len(asked) > 2 and len({str(path) for path in asked}) == 2
    assert len(parses) == 2 and _vault_parses(parses) == 1, [text[:40] for text in parses]
