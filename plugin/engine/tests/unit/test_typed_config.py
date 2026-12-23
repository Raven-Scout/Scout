"""scout.typed_config: one type and one default per key, checked when the file loads (#943)."""

from __future__ import annotations

import textwrap
from importlib.resources import as_file, files
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout import config as raw_config
from scout import typed_config as tc


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    tc.clear_cache()
    raw_config.clear_config_cache()
    monkeypatch.delenv("SCOUT_USER_EMAIL", raising=False)
    monkeypatch.delenv("SCOUT_USER_TIMEZONE", raising=False)


def _vault(tmp_path: Path, text: str | None) -> Path:
    if text is not None:
        (tmp_path / "scout-config.yaml").write_text(textwrap.dedent(text), encoding="utf-8")
    return tmp_path


def _packaged() -> dict[str, Any]:
    with as_file(files("scout") / "defaults" / "scout-config.yaml") as path:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


# ----- loading ----------------------------------------------------------------------------------------------------


def test_a_valid_file_gives_its_values_with_their_types(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault = _vault(
        tmp_path,
        """\
        budget:
          daily_usd: 20
          window_hours: 3
        run_start:
          hook_timeouts_s:
            kb_pre_filter: 30
        user:
          timezone: Europe/Prague
        features:
          tui: false
        plugin:
          version: 0.18.0
          anything: [goes, here]
        """,
    )
    cfg = tc.load(vault)
    assert cfg.problems == ()
    assert cfg.get_float("budget.daily_usd") == 20.0 and isinstance(cfg.get_float("budget.daily_usd"), float)
    assert cfg.get_int("budget.window_hours") == 3
    assert cfg.get_int("run_start.hook_timeouts_s.kb_pre_filter") == 30
    assert cfg.get_str("user.timezone") == "Europe/Prague"
    assert cfg.get_bool("features.tui") is False
    assert cfg.from_vault("budget.window_hours") and not cfg.from_vault("budget.skip_at_pct")
    assert cfg.get_float("budget.skip_at_pct") == 80.0
    assert capsys.readouterr().err == ""


def test_a_missing_file_gives_every_default(tmp_path: Path) -> None:
    cfg = tc.load(tmp_path)
    assert cfg.problems == ()
    assert all(not cfg.from_vault(s.key) for s in tc.SCHEMA)
    assert cfg.get_int("budget.window_hours") == 5


@pytest.mark.parametrize("text", ["", "\n", "# only a comment\n"])
def test_an_empty_file_gives_every_default(tmp_path: Path, text: str) -> None:
    cfg = tc.load(_vault(tmp_path, text))
    assert cfg.problems == ()
    assert cfg.get_int("budget.window_hours") == 5


def test_an_unknown_key_is_named_with_its_file_and_ignored(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault = _vault(
        tmp_path,
        """\
        not_a_setting: 1
        budget:
          window_hours: 3
          windw_hours: 4
        run_start:
          hook_timeouts_s:
            no_such_hook: 5
        """,
    )
    cfg = tc.load(vault)
    file = str(vault / "scout-config.yaml")
    assert {(p.file, p.key) for p in cfg.problems} == {
        (file, "not_a_setting"),
        (file, "budget.windw_hours"),
        (file, "run_start.hook_timeouts_s.no_such_hook"),
    }
    assert all("unknown key" in p.message for p in cfg.problems)
    assert cfg.get_int("budget.window_hours") == 3
    err = capsys.readouterr().err
    assert f"scout-config: {file}: budget.windw_hours: unknown key; ignored" in err


@pytest.mark.parametrize(
    ("text", "key", "default"),
    [
        ("budget:\n  window_hours: three\n", "budget.window_hours", 5),
        ("budget:\n  window_hours: 0\n", "budget.window_hours", 5),  # out of range
        ("budget:\n  window_hours: 2.5\n", "budget.window_hours", 5),  # not whole
        ("budget:\n  window_hours: true\n", "budget.window_hours", 5),  # a bool is not a number
        (
            'run_start:\n  hook_timeouts_s:\n    pre_session_data: "90"\n',
            "run_start.hook_timeouts_s.pre_session_data",
            180,
        ),
        ("heartbeat:\n  dirty_tree_triggers: 1\n", "heartbeat.dirty_tree_triggers", True),
        ("logs:\n  max_mb: 9\n", "logs.max_mb", 4),
    ],
)
def test_a_wrong_type_is_named_with_its_file_and_the_default_used(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], text: str, key: str, default: object
) -> None:
    vault = _vault(tmp_path, text)
    cfg = tc.load(vault)
    (problem,) = cfg.problems
    assert problem.file == str(vault / "scout-config.yaml") and problem.key == key
    assert "want " in problem.message and "using" in problem.message
    assert cfg._values[key] == default and not cfg.from_vault(key)
    assert f"{problem.file}: {key}: want " in capsys.readouterr().err


def test_a_scalar_where_a_section_belongs_keeps_the_sections_defaults(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "budget: 7\nrun_start:\n  hook_timeouts_s: 30\n"))
    assert {p.key for p in cfg.problems} == {"budget", "run_start.hook_timeouts_s"}
    assert cfg.get_int("budget.window_hours") == 5
    assert cfg.get_int("run_start.hook_timeouts_s.kb_pre_filter") == 120


def test_an_empty_section_or_key_is_unset_not_a_problem(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "budget:\nheartbeat:\n  min_gap_minutes:\n"))
    assert cfg.problems == ()
    assert cfg.get_int("heartbeat.min_gap_minutes") == 120


def test_bootstrap_state_sections_must_be_mappings_but_their_contents_are_their_own(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "connectors:\n  inputs:\n    whatever: 1\nschedule: oops\n"))
    assert [p.key for p in cfg.problems] == ["schedule"]


def test_unreadable_yaml_degrades_to_the_defaults(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tc.load(_vault(tmp_path, "budget: [unclosed\n"))
    assert cfg.get_int("budget.window_hours") == 5
    assert "ignoring unreadable scout-config.yaml" in capsys.readouterr().err


def test_a_top_level_list_degrades_to_the_defaults(tmp_path: Path) -> None:
    assert tc.load(_vault(tmp_path, "- a\n- b\n")).get_int("budget.window_hours") == 5


def test_older_spellings_count_and_the_canonical_key_wins(tmp_path: Path) -> None:
    legacy = tc.load(_vault(tmp_path, "plan:\n  rate_limit_window_hours: 2\n"))
    assert legacy.problems == () and legacy.get_int("budget.window_hours") == 2
    tc.clear_cache()
    both = tc.load(_vault(tmp_path, "budget:\n  window_hours: 3\nplan:\n  rate_limit_window_hours: 2\n"))
    assert both.get_int("budget.window_hours") == 3


def test_the_user_environment_overrides_apply(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path, "user:\n  timezone: Europe/Prague\n")
    assert tc.load(vault).get_str("user.timezone") == "Europe/Prague"
    monkeypatch.setenv("SCOUT_USER_TIMEZONE", "Asia/Tokyo")
    assert tc.load(vault).get_str("user.timezone") == "Asia/Tokyo"


def test_the_top_level_timezone_bootstrap_writes_still_counts(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "timezone: Europe/Prague\n"))
    assert cfg.problems == () and cfg.get_str("user.timezone") == "Europe/Prague"


# ----- once per process -------------------------------------------------------------------------------------------


def test_it_is_built_once_per_version_of_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raw_config, "_RACY_WINDOW_NS", -(10**12))  # every stat key trusted at once
    vault = _vault(tmp_path, "budget:\n  window_hours: 3\n")
    first = tc.load(vault)
    assert tc.load(vault) is first
    _vault(tmp_path, "budget:\n  window_hours: 4\n")
    second = tc.load(vault)
    assert second is not first and second.get_int("budget.window_hours") == 4


def test_a_problem_is_printed_once_per_process(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    vault = _vault(tmp_path, "budget:\n  window_hours: 0\n")
    tc.load(vault)
    tc.load(vault)  # a racily new file is built again, but says nothing new
    assert capsys.readouterr().err.count("budget.window_hours") == 1


def test_warn_false_keeps_quiet_and_still_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = tc.load(_vault(tmp_path, "budget:\n  window_hours: 0\n"), warn=False)
    assert [p.key for p in cfg.problems] == ["budget.window_hours"]
    assert capsys.readouterr().err == ""


# ----- the getters ------------------------------------------------------------------------------------------------


def test_a_key_the_schema_doesnt_define_is_a_programming_error(tmp_path: Path) -> None:
    cfg = tc.load(tmp_path)
    with pytest.raises(tc.UnknownSettingError):
        cfg.get_int("budget.no_such_knob")
    with pytest.raises(tc.UnknownSettingError):
        cfg.from_vault("nope")


def test_a_getter_of_the_wrong_kind_is_a_programming_error(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        tc.load(tmp_path).get_str("budget.window_hours")


def test_containers_come_back_as_copies(tmp_path: Path) -> None:
    cfg = tc.load(tmp_path)
    cfg.get_mapping("budget.per_runtime")["x"] = 1
    assert cfg.get_mapping("budget.per_runtime") == {}
    cfg.get_list("kb_lint.path_modes").append("x")
    assert cfg.get_list("kb_lint.path_modes") == []


def test_the_optional_getters_give_none_for_an_unset_nullable_key(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "agent_runtimes:\n  default: codex\n"))
    assert cfg.get_optional_str("agent_runtimes.default") == "codex"
    assert cfg.get_optional_str("models.default") is None
    assert cfg.get_optional_int("budget.window_hours") == 5


@pytest.mark.parametrize(
    ("text", "key", "want"),
    [
        ("models:\n  default: 3\n", "models.default", "want text, got 3 (a number)"),
        ("kb_lint:\n  mode: loud\n", "kb_lint.mode", "want one of report, block, got another value"),
        ("auto_update:\n  channel: [a]\n", "auto_update.channel", "want text, got a list"),
        ("kb_lint:\n  path_modes: {a: 1}\n", "kb_lint.path_modes", "want a list, got a mapping"),
        ("budget:\n  per_runtime: [1]\n", "budget.per_runtime", "want a mapping, got a list; using the default"),
        ("budget:\n  window_hours: null\n", "budget.window_hours", None),
        ("auto_update:\n  soak_hours: -1\n", "auto_update.soak_hours", "want a number of at least 0"),
    ],
)
def test_each_kind_names_what_it_wants(tmp_path: Path, text: str, key: str, want: str | None) -> None:
    cfg = tc.load(_vault(tmp_path, text), warn=False)
    found = [p.message for p in cfg.problems if p.key == key]
    if want is None:
        assert found == []
    else:
        assert len(found) == 1 and want in found[0], found


def test_describe_covers_every_kind_and_bound() -> None:
    def s(kind: tc.Kind, low: float | None = None, high: float | None = None) -> tc.Setting:
        return tc.Setting("k", kind, None, "", low, high)

    assert s("int", 1, 7).describe() == "a whole number from 1 to 7"
    assert s("float", 0).describe() == "a number of at least 0"
    assert s("int", None, 9).describe() == "a whole number of at most 9"
    assert s("bool").describe() == "true or false"
    assert s("str").describe() == "text"
    assert s("list").describe() == "a list"
    assert s("mapping").describe() == "a mapping"


def test_type_names_never_quote_text() -> None:
    assert tc._type_name(None) == "nothing"
    assert tc._type_name("secret") == "text"
    assert tc._type_name({}) == "a mapping"
    assert tc._type_name(object()) == "object"


def test_a_problem_shows_each_kind_of_default() -> None:
    def s(default: object) -> tc.Setting:
        return tc.Setting("k", "str", default, "")

    defaults: tuple[object, ...] = (None, "", "x", True, 2.5, [])
    assert [tc._shown_default(s(d)) for d in defaults] == [
        "unset",
        "empty",
        '"x"',
        "true",
        "2.5",
        "the default",
    ]


def test_a_key_that_isnt_text_is_named_and_ignored(tmp_path: Path) -> None:
    cfg = tc.load(_vault(tmp_path, "1: x\nbudget:\n  true: 2\n"), warn=False)
    assert {(p.key, p.message) for p in cfg.problems} == {
        ("1", "a key must be text; ignored"),
        ("budget.True", "a key must be text; ignored"),
    }


def test_the_cache_keeps_only_the_newest_versions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(raw_config, "_RACY_WINDOW_NS", -(10**12))
    for i in range(tc._CACHE_MAX + 3):
        (vault := tmp_path / str(i)).mkdir()
        tc.load(_vault(vault, "budget:\n  window_hours: 2\n"))
    assert len(tc._CACHE) == tc._CACHE_MAX


# ----- the schema -------------------------------------------------------------------------------------------------


def test_the_schema_is_well_formed() -> None:
    keys = [s.key for s in tc.SCHEMA]
    aliases = [a for s in tc.SCHEMA for a in s.aliases]
    assert len(keys) == len(set(keys)), "a key is listed twice"
    assert not set(keys) & set(aliases) and len(aliases) == len(set(aliases))
    for s in tc.SCHEMA:
        assert s.doc.strip() and "\n" not in s.doc, s.key
        assert not set(tc.SECTIONS) & {s.key}, f"{s.key} is both a setting and a section"
        good, why = tc.check_value(s, s.default)
        assert why == "" and good == s.default, f"{s.key}: its default fails its own check ({why})"
        assert s.kind in ("int", "float", "str") or (s.low is None and s.high is None), s.key
        assert s.kind == "str" or not s.choices, s.key


@pytest.mark.parametrize("setting", tc.SCHEMA, ids=lambda s: s.key)
def test_each_key_has_its_default_when_unset(tmp_path: Path, setting: tc.Setting) -> None:
    assert tc.build({}, "x")._values[setting.key] == setting.default


def _leaves(node: dict[str, Any], prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in node.items():
        dotted = f"{prefix}{key}"
        if dotted in tc.BY_KEY or not isinstance(value, dict):
            out[dotted] = value
        else:
            out.update(_leaves(value, f"{dotted}."))
    return out


def test_the_packaged_defaults_file_agrees_with_the_schema() -> None:
    """scout/defaults/scout-config.yaml documents the defaults; the schema is the one that holds them."""
    leaves = _leaves(_packaged())
    unknown = sorted(set(leaves) - set(tc.BY_KEY))
    assert not unknown, f"the packaged defaults set keys the schema doesn't define: {unknown}"
    differ = {k: (v, tc.BY_KEY[k].default) for k, v in leaves.items() if v != tc.BY_KEY[k].default}
    assert not differ, f"packaged value vs schema default: {differ}"
    assert tc.build(_packaged(), "packaged").problems == ()


def test_the_schema_reads_without_pyyaml() -> None:
    """The budget gate and the heartbeat take their keys from the schema on a path that keeps pyyaml out (#74)."""
    import subprocess
    import sys

    code = "import sys, scout.typed_config; print('yaml' in sys.modules, 'scout.config' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["False", "False"]


# ----- the line scanners take their keys from the schema --------------------------------------------------------


def test_the_budget_gate_scans_the_spellings_it_always_did() -> None:
    from scout.scripts import budget_check as b

    assert b._CANONICAL_NESTED_KEYS == {
        ("budget", "daily_usd"): ("daily_budget_usd", float),
        ("budget", "window_hours"): ("window_hours", int),
        ("budget", "skip_at_pct"): ("skip_threshold_pct", float),
        ("budget", "failure_backoff_minutes"): ("failure_backoff_min", int),
    }
    assert b._LEGACY_NESTED_KEYS == {
        ("plan", "daily_budget_estimate_usd"): ("daily_budget_usd", float),
        ("plan", "rate_limit_window_hours"): ("window_hours", int),
        ("thresholds", "skip_threshold_pct"): ("skip_threshold_pct", float),
        ("thresholds", "failure_backoff_minutes"): ("failure_backoff_min", int),
    }
    assert b._LEGACY_FLAT_KEYS == {
        "daily_budget_estimate_usd": ("daily_budget_usd", float),
        "rate_limit_window_hours": ("window_hours", int),
        "skip_threshold_pct": ("skip_threshold_pct", float),
        "failure_backoff_minutes": ("failure_backoff_min", int),
    }
    assert b.CONFIG_BOUNDS == {
        "daily_budget_usd": (0.0, float("inf")),
        "window_hours": (1, float("inf")),
        "skip_threshold_pct": (0.0, 100.0),
        "failure_backoff_min": (0, float("inf")),
    }


def test_the_heartbeat_scans_the_spellings_it_always_did() -> None:
    from scout.scripts import heartbeat as h

    assert h.HEARTBEAT_KEYS == (
        "min_gap_minutes",
        "off_peak_min_gap_minutes",
        "dreaming_signal_hours",
        "research_min_gap_hours",
        "dirty_tree_triggers",
    )
    assert h._INT_RANGES == {
        "off_peak_start": (0, 24),
        "off_peak_end": (0, 24),
        "min_gap_minutes": (0, 10080),
        "off_peak_min_gap_minutes": (0, 10080),
        "dreaming_signal_hours": (1, 720),
        "research_min_gap_hours": (0, 720),
    }
    assert h._CONFIG_KEYS == {k: k for k in ("off_peak_start", "off_peak_end", *h.HEARTBEAT_KEYS)}
    assert h._NESTED_CONFIG_KEYS == {
        ("off_peak", "start"): "off_peak_start",
        ("off_peak", "end"): "off_peak_end",
        **{("heartbeat", k): k for k in h.HEARTBEAT_KEYS},
    }


def test_the_hook_budgets_range_is_run_starts() -> None:
    from scout import run_start

    for hook in run_start.HOOKS:
        s = tc.BY_KEY[f"run_start.hook_timeouts_s.{hook.name}"]
        assert (s.low, s.high, s.default) == (1, run_start.MAX_TIMEOUT_S, hook.timeout_s)
    hooks = {k.rsplit(".", 1)[1] for k in tc.BY_KEY if k.startswith("run_start.hook_timeouts_s.")}
    assert hooks == set(run_start.HOOK_NAMES)


def test_a_problem_on_a_key_still_read_elsewhere_doesnt_claim_which_value_applies(tmp_path: Path) -> None:
    """vault_maintenance reads a non-boolean `enabled` as off: the typed view mustn't say "using true"."""
    (problem,) = tc.load(_vault(tmp_path, 'vault_maintenance:\n  enabled: "false"\n')).problems
    assert "using" not in problem.message and "its own fallback" in problem.message
