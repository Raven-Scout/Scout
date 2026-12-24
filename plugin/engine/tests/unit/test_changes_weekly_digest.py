"""The weekly digest message (changes map Plan 4): ``scoutctl changes digest --weekly``, ``--surface`` and ``--weeks``.

Made-up vaults only. The private note is ``people/sammy-rivers.md``; no text for a shared surface may name it."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner, Result

from scout.changes import digest as d
from scout.changes.models import Change, Signal, Why
from scout.changes.store import append_change, append_signal
from scout.cli import app
from scout.kb import outbound
from scout.kb.ontology import clear_frontmatter_cache

UTC_TZ = ZoneInfo("UTC")
MONDAY = datetime(2026, 11, 16, 13, 0, tzinfo=UTC)  # the week the message is about: Nov 9 to 15
PRIVATE_WORDS = ("sammy", "rivers", "sammy-rivers")


@pytest.fixture(autouse=True)
def _fresh_caches():
    clear_frontmatter_cache()
    outbound.clear_cache()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "Scout"
    people = root / "knowledge-base" / "people"
    people.mkdir(parents=True)
    (tmp_path / "home").mkdir()
    (people / "sammy-rivers.md").write_text(
        "---\nname: Sammy Rivers\ntype: person\nvisibility: private\naliases: [Sammy]\n---\n\nBody.\n", encoding="utf-8"
    )
    (people / "priya.md").write_text("---\nname: Priya\ntype: person\n---\n\nBody.\n", encoding="utf-8")
    return root


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    return {"HOME": str(tmp_path / "home")}


def _change(vault: Path, n: int, when: datetime, summary: str, **over) -> Change:
    base: dict = {
        "id": f"chg-{n:012x}",
        "ts": when,
        "kind": "brain-edit",
        "summary": summary,
        "why": Why("pattern", "pattern-249", "Why", inferred=False),
        "commit": f"{n:040x}",
        "files": ("SKILL.md",),
        "targets": ("briefing",),
        "author_lane": "dreaming",
    }
    change = Change(**{**base, **over})
    append_change(vault, change)
    return change


def _use(vault: Path, env: dict[str, str], when: datetime, kind: str = "app-edit", surface: str = "app") -> None:
    append_signal(Signal(ts=when, kind=kind, surface=surface), vault=vault, env=env)


def _wish(vault: Path, slug: str, title: str, priority: str = "high") -> None:
    folder = vault / "docs" / "wishlist"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{slug}.md").write_text(
        f"---\ntitle: {title}\nstatus: open\npriority: {priority}\n---\n", encoding="utf-8"
    )


def _weekly(vault: Path, env: dict[str, str], now: datetime = MONDAY, tz: ZoneInfo = UTC_TZ, **over) -> dict | None:
    return d.weekly_digest(vault, env, now=now, tz=tz, **over)


# --- which week, and when a message is owed --------------------------------------------------------------------------


def test_it_covers_the_last_full_monday_to_sunday_week(vault, env):
    for day in (9, 12, 15):
        _use(vault, env, datetime(2026, 11, day, 12, tzinfo=UTC))
    _use(vault, env, datetime(2026, 11, 8, 23, 59, tzinfo=UTC))  # the Sunday before
    _use(vault, env, datetime(2026, 11, 16, 0, 5, tzinfo=UTC))  # this Monday: next week's
    for when in (MONDAY, MONDAY + timedelta(days=2)):  # a late one is about the same week
        doc = _weekly(vault, env, when)
        assert doc is not None and doc["week_of"] == "2026-11-09"
        assert (doc["days"][0]["date"], doc["days"][-1]["date"]) == ("2026-11-09", "2026-11-15")
        assert (doc["engagement"]["this_week"], doc["engagement"]["last_week"]) == (3, 1)
        assert d.render_text(doc).startswith("What Scout is working on — week of Nov 9\n")


def test_a_change_is_in_one_weeks_message_only(vault, env):
    _change(vault, 1, datetime(2026, 11, 15, 23, tzinfo=UTC), "Sunday's", kind="upgrade")
    _change(vault, 2, datetime(2026, 11, 16, 9, tzinfo=UTC), "Monday's", kind="upgrade")
    first = _weekly(vault, env)
    second = _weekly(vault, env, MONDAY + timedelta(days=7))
    assert first is not None and [s["summary"] for s in first["shipped"]] == ["Sunday's"]
    assert second is not None and [s["summary"] for s in second["shipped"]] == ["Monday's"]


@pytest.mark.parametrize(("days", "owed"), [(0, True), (1, True), (2, True), (3, False), (5, False), (6, False)])
def test_it_is_owed_from_monday_to_wednesday(vault, env, days, owed):
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC))
    assert (_weekly(vault, env, MONDAY + timedelta(days=days)) is not None) is owed


def test_the_week_follows_the_owners_time_zone(vault, env):
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC))
    late_sunday = datetime(2026, 11, 16, 2, tzinfo=UTC)  # still Sunday evening in New York
    assert _weekly(vault, env, late_sunday, ZoneInfo("America/New_York")) is None
    assert _weekly(vault, env, late_sunday, ZoneInfo("Europe/Prague")) is not None


def test_once_sent_it_waits_for_the_next_week(vault, env):
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC))
    d.mark_weekly_sent(vault, now=MONDAY, tz=UTC_TZ)
    assert d.weekly_sent(vault) == date(2026, 11, 9)
    assert _weekly(vault, env, MONDAY + timedelta(days=1)) is None
    assert _weekly(vault, env, MONDAY + timedelta(days=7)) is not None


def test_a_run_in_a_worktree_reads_the_installed_vaults_record(vault, env, tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC))
    d.mark_weekly_sent(vault, now=MONDAY, tz=UTC_TZ)
    assert _weekly(worktree, env, owner_vault=vault) is None


@pytest.mark.parametrize(
    "text", ["", "not json", "[]", "7", '{"schema": 2, "week_of": "2026-11-09"}', '{"schema": 1, "week_of": 5}']
)
def test_an_unreadable_record_means_not_sent(vault, env, text):
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC))
    (vault / ".scout-logs").mkdir(exist_ok=True)
    (vault / ".scout-logs" / d.WEEKLY_NAME).write_text(text, encoding="utf-8")
    assert d.weekly_sent(vault) is None and _weekly(vault, env) is not None


def test_a_week_with_nothing_to_say_sends_nothing(vault, env):
    _wish(vault, "queue", "Something in the queue")
    _use(vault, env, datetime(2026, 11, 12, 12, tzinfo=UTC), "red-carried", "action-items")
    assert _weekly(vault, env) is None  # the queue and an ignored item alone
    _use(vault, env, datetime(2026, 11, 5, 12, tzinfo=UTC))
    doc = _weekly(vault, env)  # the owner stopped using Scout: that is worth saying
    assert doc is not None and doc["engagement"]["change_pct"] == -100


# --- private notes ---------------------------------------------------------------------------------------------------


def _private_week(vault: Path, env: dict[str, str]) -> None:
    when = datetime(2026, 11, 12, 12, tzinfo=UTC)
    _use(vault, env, when)
    _change(vault, 1, when, "Stops asking Sammy Rivers twice")  # testing
    _change(vault, 2, when, "Checks [[sammy-rivers]] first", kind="upgrade")  # shipped
    _change(vault, 3, when, "Greets Priya by name", kind="upgrade")
    # reviewed in the week, so learned: 14 days before Nov 12
    _change(vault, 4, when - timedelta(days=14), "Files SAMMY's receipts", targets=("t4",))
    _wish(vault, "plain", "A plain idea", "low")
    _wish(vault, "gift", "A gift for Sammy")
    _wish(vault, "sammy-rivers-party", "An idea whose file name gives it away")


def test_a_shared_surface_never_gets_an_item_that_names_a_private_note(vault, env):
    _private_week(vault, env)
    whole = _weekly(vault, env)
    assert whole is not None
    seen = d.render_text(whole).lower()
    assert "sammy rivers" in seen and "sammy's receipts" in seen and "a gift for sammy" in seen  # the canaries are real

    doc = _weekly(vault, env, hide=d.private_filter(vault, "slack"))
    assert doc is not None
    assert [s["summary"] for s in doc["shipped"]] == ["Greets Priya by name"]
    assert doc["testing"] == [] and doc["learned"] == []
    assert [w["slug"] for w in doc["up_next"]] == ["plain"]  # its slug would have named the note too
    text = d.render_text(doc)
    for word in PRIVATE_WORDS:
        assert word not in text.lower() and word not in json.dumps(doc).lower()
    # Nothing counts them or hints that something was left out, and the send check agrees.
    assert "Just shipped (1)" in text and "Testing now" not in text and "private" not in text.lower()
    assert outbound.check_outbound(vault, text, "slack") == []


def test_a_hidden_item_gives_its_place_to_the_next_one(vault, env):
    when = datetime(2026, 11, 12, 12, tzinfo=UTC)
    _change(vault, 9, when + timedelta(hours=1), "Asks Sammy less", kind="upgrade")
    for n in range(3):
        _change(vault, n, when, f"Plain {n}", kind="upgrade")
    doc = _weekly(vault, env, hide=d.private_filter(vault, "slack"))
    assert doc is not None and len(doc["shipped"]) == d.MAX_ITEMS


def test_a_week_of_only_private_items_sends_nothing(vault, env):
    _change(vault, 1, datetime(2026, 11, 12, 12, tzinfo=UTC), "Asks Sammy less", kind="upgrade")
    assert _weekly(vault, env) is not None
    assert _weekly(vault, env, hide=d.private_filter(vault, "slack")) is None


def test_an_owner_only_surface_hides_nothing_and_an_unknown_one_is_shared(vault):
    text = "Asks Sammy less"
    assert d.private_filter(vault, "telegram_private_chat")(text) is False
    assert d.private_filter(vault, "slack")(text) is True and d.private_filter(vault, "made-up")(text) is True


# --- the command -----------------------------------------------------------------------------------------------------


@pytest.fixture
def cli(vault, env, monkeypatch):
    import datetime as real

    class Clock(real.datetime):
        at = MONDAY

        @classmethod
        def now(cls, tz=None):
            return cls.at.astimezone(tz)

    monkeypatch.setattr(real, "datetime", Clock)  # the command imports datetime when it runs
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setenv("HOME", env["HOME"])
    monkeypatch.setenv("TZ", "UTC")
    for name in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(name, raising=False)
    (vault / "scout-config.yaml").write_text("timezone: UTC\n", encoding="utf-8")

    def run(*args: str, at: datetime = MONDAY, **extra: str) -> Result:
        Clock.at = at
        return CliRunner().invoke(app, ["changes", "digest", *args], env=extra)

    return run


def test_cli_weekly_prints_until_it_is_marked_sent(cli, vault, env):
    _private_week(vault, env)
    run = {"SCOUT_MODE": "morning-briefing"}  # a scheduled run may read it and record the send
    out = cli("--weekly", "--surface", "slack", **run)
    assert out.exit_code == 0, out.output
    assert out.stdout.startswith("What Scout is working on — week of Nov 9") and "Priya" in out.stdout
    assert not any(word in out.output.lower() for word in PRIVATE_WORDS)
    assert cli("--weekly", **run).stdout == out.stdout  # printing isn't sending; slack is the default surface
    assert (sent := cli("--weekly", "--sent", **run)).exit_code == 0 and sent.output == ""
    again = cli("--weekly", "--surface", "slack", at=MONDAY + timedelta(days=1), **run)
    assert again.exit_code == 0 and again.output == ""


def test_cli_plain_digest_is_whole_for_the_owner_and_filtered_for_a_surface(cli, vault, env):
    _private_week(vault, env)
    at = datetime(2026, 11, 13, 12, tzinfo=UTC)
    assert "Sammy Rivers" in cli(at=at).stdout
    for args in (("--surface", "slack"), ("--surface", "slack", "--json")):
        out = cli(*args, at=at)
        assert out.exit_code == 0 and not any(word in out.output.lower() for word in PRIVATE_WORDS)


def test_cli_prints_nothing_when_the_name_runs_over_two_items(cli, vault, env):
    when = datetime(2026, 11, 12, 12, tzinfo=UTC)
    _change(vault, 1, when, "Ends in what it learned", kind="upgrade")
    note = vault / "knowledge-base" / "people" / "working-on.md"  # the digest's own words are its name
    note.write_text("---\nname: Scout Is Working On\ntype: person\nvisibility: private\n---\n", encoding="utf-8")
    out = cli("--weekly")
    assert out.exit_code == 1 and out.stdout == "" and "nothing was printed" in out.output


@pytest.mark.parametrize("reader", ["delegate:helper", "elsewhere", "agent:person:priya@example.com", "nonsense"])
def test_cli_refuses_a_reader_that_cannot_see_the_whole_vault(cli, vault, env, reader):
    _private_week(vault, env)
    for args in ((), ("--json",), ("--weekly",), ("--weekly", "--sent"), ("--surface", "vault"), ("--weeks", "8")):
        out = cli(*args, SCOUT_READER=reader)
        assert out.exit_code == 3 and "refused" in out.output, args
        assert not any(word in out.output.lower() for word in PRIVATE_WORDS)
    assert d.weekly_sent(vault) is None


def test_cli_runs_in_a_delegates_own_mirror(cli, vault, env):
    from scout.delegate_mirror import MANIFEST_PATH

    manifest = vault / MANIFEST_PATH
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({"generator": "scoutctl delegate sync"}), encoding="utf-8")
    assert cli(SCOUT_READER="delegate:helper").exit_code == 0


@pytest.mark.parametrize(
    "args",
    [("--sent",), ("--weekly", "--sent", "--json"), ("--weekly", "--sent", "--surface", "slack")]
    + [("--weekly", "--weeks", "8"), ("--weeks", "8", "--json"), ("--weeks", "27")],
)
def test_cli_refuses_options_that_do_not_go_together(cli, vault, args):
    assert cli(*args).exit_code == 2
    assert d.weekly_sent(vault) is None


def test_cli_says_when_the_send_could_not_be_recorded(cli, vault, monkeypatch):
    monkeypatch.setattr("scout.changes.store.atomic_write_json", lambda *_: False)
    out = cli("--weekly", "--sent")
    assert out.exit_code == 2 and "could not save" in out.output


def test_cli_prints_nothing_when_the_shared_notes_record_is_unreadable(cli, vault, env, monkeypatch):
    from scout.kb.shared_reads import SharedReadsUnreadable

    def broken(*_):
        raise SharedReadsUnreadable("the shared-notes record can't be read")

    _private_week(vault, env)
    monkeypatch.setattr("scout.kb.outbound.outbound_terms", broken)
    out = cli("--weekly")
    assert out.exit_code == 2 and out.stdout == ""


def test_cli_weeks_adds_a_trend_that_ends_on_this_week(cli, vault, env):
    at = datetime(2026, 11, 18, 12, tzinfo=UTC)
    for week, uses in enumerate((4, 2, 0, 1)):  # newest first
        for n in range(uses):
            _use(vault, env, at - timedelta(days=7 * week, hours=n))
    out = cli("--weeks", "8", at=at)
    assert out.exit_code == 0, out.output
    assert "Your engagement: 4 this week (↑ 100% vs last)" in out.stdout
    assert out.stdout.rstrip("\n").endswith("\n  ▁▁▁▁▃▁▅█  your engagement, last 8 weeks")
    one = cli("--weeks", "1", at=at)  # the digest still reads the two weeks it needs
    assert "(↑ 100% vs last)" in one.stdout and one.stdout.rstrip("\n").endswith("  █  your engagement, last 1 week")


def test_cli_weeks_draws_nothing_without_engagement(cli, vault):
    out = cli("--weeks", "8")
    assert out.exit_code == 0 and "last 8 weeks" not in out.stdout
