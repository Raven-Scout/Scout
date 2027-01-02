"""The desktop notice that a briefing is ready: when it shows, what it names, and that no private note reaches it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import briefing_notice as bn
from scout import notify_desktop
from scout.cli import app

DAY = "2026-11-20"
TEMPLATE = Path(__file__).resolve().parents[3] / "templates" / "run-scout.sh.tmpl"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    for sub in ("action-items/context", "knowledge-base/topics", ".scout-logs"):
        (v / sub).mkdir(parents=True)
    configure(v)
    note(v, "knowledge-base/topics/tulip-merger.md", "Tulip Merger")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv("SCOUT_EVAL_TODAY", DAY)
    return v


def configure(vault: Path, enabled: str = "[github]", notify: str = "") -> None:
    text = f"user:\n  name: Alex\n  timezone: UTC\nconnectors:\n  enabled: {enabled}\n{notify}"
    (vault / "scout-config.yaml").write_text(text, encoding="utf-8")


def note(vault: Path, rel: str, title: str, visibility: str = "private") -> None:
    text = f"---\nvisibility: {visibility}\ntitle: {title}\n---\n# {title}\n"
    (vault / rel).write_text(text, encoding="utf-8")


def briefing(vault: Path, red: str = "", yellow: str = "", *, head: str = "", rest: str = "") -> Path:
    path = vault / f"action-items/action-items-{DAY}.md"
    path.write_text(f"{head}# Action items\n\n## 🟡 To Do\n{yellow}\n## 🔴 Urgent\n{red}\n{rest}", encoding="utf-8")
    return path


def body(vault: Path) -> list[str]:
    return bn.compose(vault).body.splitlines()


# --- what it names ----------------------------------------------------------------------------------------------------


def test_urgent_first_then_to_do_at_most_three_in_plain_words(vault: Path) -> None:
    briefing(
        vault,
        red="- [ ] [#A1A1] 🔴 **Send the [report](https://example.org/r) to [[people/priya|Priya]]** — by noon\n",
        yellow="".join(f"- [ ] [#T{n}T{n}] 🟡 **Item {n}** — detail {n}\n" for n in range(1, 5)),
    )
    assert body(vault) == ["• Send the report to Priya", "• Item 1", "• Item 2"]


def test_done_snoozed_and_other_sections_are_left_out(vault: Path) -> None:
    briefing(
        vault,
        red="- [x] [#A1A1] **Done** — x\n"
        "- [ ] [#B2B2] **Later** — x\n  - snoozed-until: 2026-11-21\n"
        "- [ ] [#C3C3] **Back today** — x\n  - snoozed-until: 2026-11-20\n",
        rest="## 🐾 Personal\n- [ ] [#D4D4] **Dentist** — x\n",
    )
    assert body(vault) == ["• Back today"]


@pytest.mark.parametrize(
    "item",
    [
        "- [ ] [#P1P1] **Sign the Tulip Merger** — x\n",
        "- [ ] [#P1P1] **Sign the papers** — for [[tulip-merger]]\n",
        "- [ ] [#P1P1] **Sign the papers** — x\n  - a detail\n\n    about the tulip merger\n",
        "- [ ] [#P1P1] **Sign the papers** — x\n  - [ ] ask about tulip merger\n",
        "- [ ] [#P1P1] **Sign the papers** — x %%privacy:allow tulip-merger%% [[tulip-merger]]\n",
        "- [ ] [#P1P1] **Sign the Tu**lip Merger** — x\n",
    ],
)
def test_an_item_that_names_a_private_note_never_shows(vault: Path, item: str) -> None:
    briefing(vault, red=item + "- [ ] [#A1A1] **Fine** — x\n")
    assert body(vault) == ["• Fine"]


def test_an_item_with_a_private_context_note_never_shows(vault: Path) -> None:
    note(vault, "action-items/context/P1P1.md", "P1P1")
    briefing(vault, red="- [ ] [#P1P1] **Quiet** — x\n- [ ] [#A1A1] **Fine** — x\n")
    assert body(vault) == ["• Fine"]


def test_an_item_under_a_private_parent_never_shows(vault: Path) -> None:
    note(vault, "action-items/context/GONE.md", "GONE")
    briefing(
        vault,
        red="- [ ] [#P1P1] **Papers** — [[tulip-merger]]\n",
        yellow="- [ ] [#C1C1] **Child** — x\n  - parent: #P1P1\n"
        "- [ ] [#C2C2] **Grandchild** — x\n  - parent: #C1C1\n"
        "- [ ] [#C3C3] **Child of a private task not on today's list** — x\n  - parent: #GONE\n",
    )
    assert body(vault) == [bn.NO_ITEMS]


def test_nothing_says_that_something_was_left_out(vault: Path) -> None:
    briefing(vault, red="- [ ] [#P1P1] **Sign it** — [[tulip-merger]]\n")
    assert bn.compose(vault) == bn.Notice(bn.TITLE, bn.NO_ITEMS, 0)


def test_a_private_daily_file_shows_no_item(vault: Path) -> None:
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n", head="---\nvisibility: private\n---\n")
    assert body(vault) == [bn.NO_ITEMS]


@pytest.mark.parametrize("broken", ["all_labels", "private_terms", "with_shared", "find_mentions", "load_policy"])
def test_when_privacy_cant_be_checked_no_item_shows(vault: Path, monkeypatch, broken: str) -> None:
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n")
    assert body(vault) == ["• Fine"]
    monkeypatch.setattr(f"scout.item_privacy.{broken}", lambda *a, **k: 1 / 0)
    assert body(vault) == [bn.NO_ITEMS]


# --- when it shows ----------------------------------------------------------------------------------------------------


def why(vault: Path, mode: str = "morning-briefing", started: float = 0) -> str | None:
    return bn.why_not(vault, mode=mode, started=started)


@pytest.mark.parametrize(
    ("enabled", "notify", "shows"),
    [
        ("[github]", "", True),
        ("[]", "", True),
        ("[github, slack]", "", False),
        ("[telegram]", "", False),
        ("['notify:telegram']", "", False),
        ("[slack, telegram]", "notify:\n  wrap_channels: [telegram]\n", False),
        ("[slack]", "notify:\n  wrap_channels: [telegram]\n", True),
        ("[slack]", "notify:\n  desktop_briefing: always\n", True),
        ("[github]", "notify:\n  desktop_briefing: never\n", False),
        ("[github]", "notify:\n  desktop_briefing: nonsense\n", True),
    ],
)
def test_the_setting_and_the_chat_apps_decide(vault: Path, enabled: str, notify: str, shows: bool) -> None:
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n")
    configure(vault, enabled, notify)
    assert (why(vault) is None) is shows


@pytest.mark.parametrize("mode", ["morning-consolidation", "dreaming-nightly", "manual", ""])
def test_only_a_briefing_gets_one(vault: Path, mode: str) -> None:
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n")
    assert why(vault, "weekend-briefing") is None
    assert why(vault, mode) == "not a briefing"


def test_no_notice_when_the_run_wrote_no_list(vault: Path) -> None:
    assert why(vault) == "today's list isn't there"
    path = briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n")
    os.utime(path, (1000, 1000))
    assert why(vault, started=1001) == "this run didn't write today's list"
    assert why(vault, started=1000) is None


def test_no_notice_for_a_list_carried_forward_from_yesterday(vault: Path) -> None:
    from scout.action_items.materialize import _BANNER

    banner = _BANNER.format(now="06:00 UTC", prev="2026-11-19")
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n", head=f"{banner}\n\n")
    assert "carried forward" in (why(vault) or "")


# --- the command and the runner ---------------------------------------------------------------------------------------


def notify(*args: str) -> tuple[int, str]:
    r = CliRunner().invoke(app, ["notify", "briefing", *args])
    return r.exit_code, r.output


def test_the_command_shows_a_quiet_notice_and_logs_no_title(vault: Path, monkeypatch) -> None:
    sent: list[tuple[str, str, dict]] = []
    monkeypatch.setattr(notify_desktop, "send", lambda t, b, **k: sent.append((t, b, k)) or True)
    briefing(vault, red="- [ ] [#A1A1] **Fine** — x\n")
    assert notify("--mode", "morning-briefing", "--started", "1") == (0, "briefing notice: shown, 1 items\n")
    assert sent == [(bn.TITLE, "• Fine", {"quiet": True})]
    assert notify("--mode", "dreaming-nightly")[0] == 0 and len(sent) == 1
    assert notify("--dry-run") == (0, f"{bn.TITLE}\n• Fine\n") and len(sent) == 1


def test_a_failure_never_fails_the_run(vault: Path, monkeypatch) -> None:
    monkeypatch.setattr(bn, "why_not", lambda *a, **k: 1 / 0)
    assert notify("--mode", "morning-briefing")[0] == 0


def test_the_runner_asks_after_the_ids_are_in_and_only_when_the_run_went_well() -> None:
    text = TEMPLATE.read_text(encoding="utf-8")
    at = text.index('"$SCOUTCTL_BIN" notify briefing --mode "$MODE" --started "$START_TIME"')
    assert text.index("scout_step post_session_backfill") < at < text.rindex('"$OUTCOME" record')
    assert '>> "$LOG_FILE" 2>&1 || true' in text[at : text.index("\n", at)]
    assert text[:at].rstrip().splitlines()[-2] == 'if [ "$EXIT_CODE" -eq 0 ]; then'
