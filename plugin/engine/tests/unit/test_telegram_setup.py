"""`scoutctl telegram setup` against a stand-in for Telegram: no real bot, token or network."""

from __future__ import annotations

import os
import pty
import re
import select
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from scout import telegram_setup as ts
from scout.cli import app
from scout.errors import ConfigError
from scout.scripts.bootstrap import BootstrapConfig, install
from scout.scripts.custom_connector_ops import enable_builtin
from scout.telegram_inbound import bot
from scout.telegram_inbound.classify import is_cheap
from scout.telegram_inbound.ledger import InboundMessage, Ledger
from tests._telegram_standin import TOKEN, Standin

ENGINE = Path(__file__).resolve().parents[2]
PLUGIN = ENGINE.parent
OWNER, STRANGER = 987654321, 555000111
CODE = "scout-24682468"
TOKEN_2 = "222333444:" + "BBstandinTokenForTestsOnly_not-real"


@pytest.fixture
def tg(monkeypatch: pytest.MonkeyPatch) -> Iterator[Standin]:
    with Standin() as s:
        monkeypatch.setattr(bot, "TELEGRAM_API", s.url)
        monkeypatch.setattr(ts, "RETRY_S", 0.01)
        yield s


@pytest.fixture
def secrets_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    d = tmp_path / "secrets"
    monkeypatch.setenv("SCOUT_SECRETS_DIR", str(d))
    return d


class Talk:
    """The owner at the keyboard. ``on_code`` is what they do in Telegram once the code is on screen."""

    def __init__(self, on_code: Callable[[str], None] = lambda code: None, answers: dict[str, bool] | None = None):
        self.said: list[str] = []
        self.on_code, self.answers = on_code, answers or {}

    def say(self, text: str) -> None:
        self.said.append(text)
        if m := re.search(r"send it this code: (\S+)", text):
            self.on_code(m.group(1))

    def ask(self, question: str, default: str = "") -> str:
        raise AssertionError(f"unexpected question: {question}")

    def confirm(self, question: str, default: bool) -> bool:
        self.said.append(question)
        return next((a for k, a in self.answers.items() if k in question), default)

    @property
    def text(self) -> str:
        return "\n".join(self.said)


def _deps(tokens: list[str] | None = None, status: str = "applied", **kw) -> ts.Deps:
    pasted = iter(tokens if tokens is not None else [TOKEN])
    kw.setdefault("enable", lambda: (status, "why"))
    kw.setdefault("answer", lambda: "on")
    return ts.Deps(read_hidden=lambda prompt: next(pasted), new_code=lambda: CODE, **kw)


def _store(d: Path, token: str = TOKEN, chat: str = str(OWNER)) -> None:
    d.mkdir(mode=0o700)
    for name, value in ((ts.TOKEN_FILE, token), (ts.CHAT_FILE, chat)):
        (d / name).write_text(value)
        (d / name).chmod(0o600)


def _store_again(d: Path) -> None:
    """:func:`_store` into the folder a stopped setup left empty."""
    d.rmdir()
    _store(d)


def _read(d: Path) -> tuple[str, str]:
    return (d / ts.TOKEN_FILE).read_text(), (d / ts.CHAT_FILE).read_text()


# ----- the whole setup --------------------------------------------------------


@pytest.mark.parametrize("form", ["/start {}", "{}", "/START  {}"])
def test_connects_the_chat_that_sends_the_code(tg: Standin, secrets_dir: Path, tmp_path: Path, form: str) -> None:
    talk = Talk(lambda code: tg.message(OWNER, form.format(code)))
    assert ts.run(tmp_path / "v", talk, _deps()) == 0
    assert _read(secrets_dir) == (TOKEN, str(OWNER))
    assert secrets_dir.stat().st_mode & 0o777 == 0o700
    assert all(f.stat().st_mode & 0o777 == 0o600 for f in secrets_dir.iterdir())
    assert [(m["chat_id"], m["text"]) for m in tg.sent] == [(OWNER, ts.TEST_MESSAGE)]
    assert f"https://t.me/example_scout_bot?start={CODE}" in talk.text
    assert ts.ONLY_SENDS in talk.text
    assert TOKEN not in talk.text and TOKEN.split(":")[1] not in talk.text
    assert tg.waiting == []  # the code is gone, so replies turned on later don't read it
    assert bot.read_credentials() == (TOKEN, OWNER)


def test_only_the_code_in_a_private_chat_counts(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    """A stranger who found the bot first, a guess, a group and a forwarded code are all passed over."""

    def telegram(code: str) -> None:
        for i in range(120):  # more than one page of getUpdates
            tg.message(STRANGER, f"hello {i}", name="Mallory")
        tg.message(STRANGER, "/start scout-00000000")
        tg.message(STRANGER, f"my code is {code}")
        tg.message(OWNER, code, chat=-100123, kind="supergroup")
        tg.message(STRANGER, code, forward_origin={"type": "user"})
        tg.message(STRANGER, code, chat=OWNER)  # the sender isn't the chat's owner
        tg.message(OWNER, f"/start {code}", name="Alex")

    talk = Talk(telegram)
    assert ts.run(tmp_path / "v", talk, _deps()) == 0
    assert _read(secrets_dir)[1] == str(OWNER)
    assert {m["chat_id"] for m in tg.sent} == {OWNER}
    assert "Mallory" not in talk.text and "Got it, Alex" in talk.text


@pytest.mark.parametrize(
    ("chat", "sender"),
    [
        ({}, {"id": STRANGER}),
        ({"type": "group"}, {}),
        ({"type": "channel"}, {}),
        ({"id": -5}, {"id": -5}),
        ({"id": True}, {"id": True}),
        ({}, {"is_bot": True}),
    ],
)
def test_each_check_on_the_owner_stands_alone(chat: dict, sender: dict) -> None:
    def update(chat: dict, sender: dict) -> dict:
        message = {"text": CODE, "chat": {"id": OWNER, "type": "private", **chat}}
        return {"update_id": 1, "message": {**message, "from": {"id": OWNER, "is_bot": False, **sender}}}

    assert ts.owner_of(update({}, {}), CODE) == (OWNER, "you")
    assert ts.owner_of(update(chat, sender), CODE) is None


def test_a_name_cant_write_to_the_terminal(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    talk = Talk(lambda code: tg.message(OWNER, code, name="A\x1b[2Jlex\x07"))
    assert ts.run(tmp_path / "v", talk, _deps()) == 0
    assert "\x1b" not in talk.text and "\x07" not in talk.text


def test_a_code_sent_while_scout_waits_arrives(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    talk = Talk(lambda code: threading.Timer(0.3, tg.message, (OWNER, code)).start())
    tg.fail_next = [500, 409, 502]  # a dropped line or another reader doesn't end the wait
    assert ts.run(tmp_path / "v", talk, _deps()) == 0
    assert _read(secrets_dir)[1] == str(OWNER)


def test_no_code_offers_a_new_one_then_stops(
    tg: Standin, secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ts, "WAIT_S", 0.0)
    talk = Talk(answers={"Try again": False})
    assert ts.run(tmp_path / "v", talk, _deps()) == 1
    assert talk.said[-1] == ts.NOTHING_SAVED
    assert list(secrets_dir.iterdir()) == []


# ----- the token --------------------------------------------------------------


def test_the_token_is_found_in_botfathers_line_and_bad_ones_are_asked_again(
    tg: Standin, secrets_dir: Path, tmp_path: Path
) -> None:
    talk = Talk(lambda code: tg.message(OWNER, code))
    assert ts.run(tmp_path / "v", talk, _deps(["hello", TOKEN_2, f"Use this token: {TOKEN} "])) == 0
    assert "isn't a bot token" in talk.text and "doesn't know that token" in talk.text
    assert TOKEN_2 not in talk.text


def test_three_bad_tokens_stop(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    assert ts.run(tmp_path / "v", talk := Talk(), _deps(["", "x", TOKEN_2])) == 1
    assert "run this again" in talk.said[-1] and list(secrets_dir.iterdir()) == []


def test_a_bot_another_program_uses_is_refused(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    tg.webhook = "https://example.com/hook?key=hookkey"
    assert ts.run(tmp_path / "v", talk := Talk(), _deps()) == 1
    assert "another program" in talk.text and "hookkey" not in talk.text
    assert list(secrets_dir.iterdir()) == []


def test_no_network_says_so_without_the_token(
    secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bot, "TELEGRAM_API", "http://127.0.0.1:9")
    assert ts.run(tmp_path / "v", talk := Talk(), _deps()) == 1
    assert "couldn't reach Telegram" in talk.said[-1] and TOKEN not in talk.text


@pytest.mark.parametrize(("status", "says"), [(429, "slow down"), (503, "has a problem right now")])
def test_telegrams_own_trouble_is_told_apart(secrets_dir: Path, tmp_path: Path, status: int, says: str) -> None:
    def refuse(url: str, **kw) -> dict:
        raise bot.TelegramApiError(f"HTTP {status}", status=status)

    assert ts.run(tmp_path / "v", talk := Talk(), _deps(http_post=refuse)) == 1
    assert says in talk.said[-1]
    _store_again(secrets_dir)  # the same on a second run, which keeps the connection it has
    assert ts.run(tmp_path / "v", talk := Talk(), _deps([], http_post=refuse)) == 1
    assert says in talk.said[-1] and _read(secrets_dir) == (TOKEN, str(OWNER))


def test_an_answer_that_isnt_a_bot_stops(secrets_dir: Path, tmp_path: Path) -> None:
    odd = {"ok": True, "result": {"username": "not a name\x1b[2J"}}
    assert ts.run(tmp_path / "v", talk := Talk(), _deps(http_post=lambda url, **kw: odd)) == 1
    assert "not with a bot" in talk.said[-1]


def test_a_token_revoked_while_waiting_stops(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    def revoke(code: str) -> None:
        tg.token = TOKEN_2

    assert ts.run(tmp_path / "v", talk := Talk(revoke), _deps()) == 1
    assert "no longer accepts this token" in talk.said[-1] and list(secrets_dir.iterdir()) == []


def test_a_code_telegram_wont_drop_still_connects(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    def post(url: str, *, json: dict, timeout: float) -> dict:
        if url.endswith("/getUpdates") and json["timeout"] == 0:
            raise bot.TelegramApiError("HTTP 502", status=502)
        return bot.default_http_post(url, json=json, timeout=timeout)

    talk = Talk(lambda code: tg.message(OWNER, code))
    assert ts.run(tmp_path / "v", talk, _deps(http_post=post)) == 0
    assert _read(secrets_dir) == (TOKEN, str(OWNER))


def test_a_terminal_that_shows_the_paste_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    import getpass
    import warnings

    def shows(prompt: str) -> str:
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning, stacklevel=2)
        raise AssertionError("read the token in the open")

    monkeypatch.setattr(getpass, "getpass", shows)
    with pytest.raises(ts.SetupStopped, match="can't hide"):
        ts._read_hidden("Bot token: ")


# ----- where it is kept -------------------------------------------------------


@pytest.mark.parametrize("inside", ["", ".secrets"])
def test_never_inside_the_vault(tg: Standin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, inside: str) -> None:
    vault = tmp_path / "v"
    vault.mkdir()
    (tmp_path / "link").symlink_to(vault)
    monkeypatch.setenv("SCOUT_SECRETS_DIR", str(tmp_path / "link" / inside))
    assert ts.run(vault, talk := Talk(), _deps([])) == 1  # refused before the token is asked for
    assert "must never go" in talk.said[-1] and list(vault.iterdir()) == []


def test_a_failed_test_message_or_ctrl_c_keeps_the_old_connection(
    tg: Standin, secrets_dir: Path, tmp_path: Path
) -> None:
    _store(secrets_dir, token=TOKEN_2, chat="42")
    tg.blocked = {OWNER}
    talk = Talk(lambda code: tg.message(OWNER, code))
    assert ts.run(tmp_path / "v", talk, _deps()) == 1
    assert _read(secrets_dir) == (TOKEN_2, "42")

    def ctrl_c(code: str) -> None:
        raise KeyboardInterrupt

    assert ts.run(tmp_path / "v", talk := Talk(ctrl_c), _deps()) == 1
    assert talk.said[-1] == ts.NOTHING_SAVED and _read(secrets_dir) == (TOKEN_2, "42")


def test_an_open_secrets_folder_is_made_private(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    secrets_dir.mkdir()
    secrets_dir.chmod(0o755)
    assert ts.run(tmp_path / "v", Talk(lambda code: tg.message(OWNER, code)), _deps()) == 0
    assert secrets_dir.stat().st_mode & 0o777 == 0o700


def test_a_folder_that_cant_be_written_says_so(tg: Standin, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "file").write_text("")
    monkeypatch.setenv("SCOUT_SECRETS_DIR", str(tmp_path / "file" / "secrets"))
    assert ts.run(tmp_path / "v", talk := Talk(), _deps([])) == 1
    assert "couldn't save" in talk.said[-1]


# ----- running it again -------------------------------------------------------


def test_again_sends_a_test_and_turns_summaries_on(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    _store(secrets_dir)
    tg.known.add(OWNER)
    on: list[int] = []
    deps = _deps([], enable=lambda: (on.append(1), ("applied", ""))[1])
    assert ts.run(tmp_path / "v", talk := Talk(), deps) == 0
    assert "already connected to @example_scout_bot" in talk.text
    assert len(tg.sent) == 1 and on == [1]


def test_again_when_another_program_took_the_bot(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    _store(secrets_dir)
    tg.webhook = "https://example.com/hook"
    assert ts.run(tmp_path / "v", talk := Talk(), _deps([""] * ts.TOKEN_TRIES)) == 1
    assert "another program" in talk.text and "Step 1 of 3" in talk.text


def test_again_with_a_damaged_token_starts_over(tg: Standin, secrets_dir: Path, tmp_path: Path) -> None:
    _store(secrets_dir, token="half-a-token")
    assert ts.run(tmp_path / "v", Talk(lambda code: tg.message(OWNER, code)), _deps()) == 0
    assert _read(secrets_dir) == (TOKEN, str(OWNER))


@pytest.mark.parametrize(
    ("token", "chat", "says"),
    [
        (TOKEN_2, str(OWNER), "no longer accepts it"),
        (TOKEN, "-100123", "your own private chat"),
        (TOKEN, "777", "wouldn't deliver"),
    ],
)
def test_again_with_a_broken_connection_starts_over(
    tg: Standin, secrets_dir: Path, tmp_path: Path, token: str, chat: str, says: str
) -> None:
    _store(secrets_dir, token=token, chat=chat)
    talk = Talk(lambda code: tg.message(OWNER, code))
    assert ts.run(tmp_path / "v", talk, _deps()) == 0
    assert says in talk.text and _read(secrets_dir) == (TOKEN, str(OWNER))


def _message(i: int) -> InboundMessage:
    return InboundMessage(message_id=i, date=1, text="hi", reply_to_text=None, forwarded=False, kind="text")


@pytest.mark.parametrize(("old", "kept"), [(TOKEN, True), (TOKEN_2, False)])
def test_a_new_bot_starts_with_an_empty_record(
    tg: Standin, secrets_dir: Path, tmp_path: Path, old: str, kept: bool
) -> None:
    """The old bot's offset would hide every message to the new one."""
    vault = tmp_path / "v"
    _store(secrets_dir, token=old)
    ledger = Ledger(vault)
    with ledger.locked():
        ledger.add(_message(5))
        ledger.set_poll_state(offset=900_000, last_poll_at="x", last_error=None)
    talk = Talk(lambda code: tg.message(OWNER, code), answers={"Keep it": False})
    assert ts.run(vault, talk, _deps()) == 0
    assert (ledger.get(5) is not None) is kept
    assert (ledger.get_poll_state().get("offset") == 900_000) is kept
    assert len(list((vault / ".scout-state" / "telegram-inbound").glob("*.old-bot-*"))) == (0 if kept else 2)


def test_waiting_messages_are_left_for_scout_when_replies_are_on(
    tg: Standin, secrets_dir: Path, tmp_path: Path
) -> None:
    vault = tmp_path / "v"
    _store(secrets_dir)
    (vault / ".scout-state").mkdir(parents=True)
    (vault / ".scout-state" / "triggers.yaml").write_text(
        "triggers:\n- {id: t, source: telegram, match: {type: message}, daily_fire_cap: 5,"
        " action: {kind: run_skill, skill: scout-respond, runner: run-respond.sh}}\n"
    )
    tg.message(OWNER, "what's due today?")
    talk = Talk(lambda code: tg.message(OWNER, code), answers={"Keep it": False})
    assert ts.run(vault, talk, _deps()) == 0
    assert tg.waiting == ["what's due today?", CODE]
    assert "also answers messages" in talk.text and "Turn answers on?" not in talk.text


def test_replies_on_reads_the_trigger_file(tmp_path: Path) -> None:
    assert not ts.replies_on(tmp_path)
    (tmp_path / ".scout-state").mkdir()
    (tmp_path / ".scout-state" / "triggers.yaml").write_text("triggers: [oops")
    assert ts.replies_on(tmp_path)


def _code() -> str:
    return ts.Deps(enable=lambda: ("applied", ""), answer=lambda: "on").new_code()


def test_a_setup_code_never_starts_a_run() -> None:
    code = _code()
    assert re.fullmatch(r"scout-\d{8}", code)
    assert is_cheap(f"/start {code}") and is_cheap(code)
    assert not is_cheap("scout-research") and not is_cheap(f"{code} what's due?")


# ----- turning summaries on ---------------------------------------------------


@pytest.mark.parametrize(
    ("status", "rc", "says"),
    [
        ("applied", 0, "now send their summaries"),
        ("not-chosen", 0, "leaves Telegram out"),
        ("no-vault", 0, "scoutctl setup"),
        ("deferred", 0, "/scout-update"),
        ("conflict", 0, "/scout-update"),
        ("busy", 4, "again when it has finished"),
        ("error", 1, "couldn't turn its summaries on"),
    ],
)
def test_what_the_owner_is_told(
    tg: Standin, secrets_dir: Path, tmp_path: Path, status: str, rc: int, says: str
) -> None:
    talk = Talk(lambda code: tg.message(OWNER, code))
    assert ts.run(tmp_path / "v", talk, _deps(status=status)) == rc
    assert says in talk.text


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    install(
        BootstrapConfig(
            vault=v,
            plugin_root=PLUGIN,
            instance_name="Scout",
            instance_name_lower="scout",
            user_name="Alex",
            user_email="alex@example.com",
            timezone="America/New_York",
            platform="macos",
            plugin_version="0.0.0",
            enabled_connectors={"slack"},
            connector_inputs={"user_slack_id": "U0123"},
            skip_jobs=True,
        )
    )
    return v


def _enable(vault: Path) -> str:
    return enable_builtin(vault, "telegram", plugin_root=PLUGIN, plugin_version="0.0.0").status


def _state(vault: Path) -> str:
    return ts.summaries_state(vault, plugin_root=PLUGIN, plugin_version="0.0.0")[0]


def test_enable_puts_the_step_in_the_vault(vault: Path) -> None:
    assert _state(vault) == "deferred"
    first, rest = (vault / "SKILL.md").read_text().split("\n## ", 1)
    (vault / "SKILL.md").write_text(f"{first}\nMy own line.\n\n## {rest}")
    assert _enable(vault) == "applied"
    config = yaml.safe_load((vault / "scout-config.yaml").read_text())["connectors"]
    assert config["enabled"] == ["slack", "telegram"] and config["inputs"] == {"user_slack_id": "U0123"}
    skill = (vault / "SKILL.md").read_text()
    assert "## Telegram Notification" in skill and "My own line." in skill
    assert not (vault / ".scout-state" / "triggers.yaml").exists()  # replies stay off
    assert _state(vault) == "applied"
    assert _enable(vault) == "unchanged"


def test_enable_respects_the_chosen_channel_and_a_running_session(vault: Path) -> None:
    with (vault / "scout-config.yaml").open("a") as f:
        f.write("\nnotify:\n  wrap_channels: [slack]\n")
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(str(os.getpid()))
    assert _enable(vault) == "busy"
    lock.unlink()
    assert _enable(vault) == "applied"
    assert _state(vault) == "not-chosen"


def test_enable_reports_a_broken_config(vault: Path, tmp_path: Path) -> None:
    (vault / "scout-config.yaml").write_text("connectors: [oops")
    assert _enable(vault) == "error"
    assert _enable(tmp_path / "nowhere") == "error"


# ----- replies ----------------------------------------------------------------


def _triggers(vault: Path) -> Path:
    return vault / ".scout-state" / "triggers.yaml"


@pytest.mark.parametrize("yes", [True, False])
def test_the_last_question_turns_replies_on(tg: Standin, secrets_dir: Path, vault: Path, yes: bool) -> None:
    from scout.triggers.sources.telegram import TelegramSource

    talk = Talk(lambda code: tg.message(OWNER, code), answers={"Turn answers on?": True} if yes else {})
    assert ts.run(vault, talk, _deps(answer=lambda: ts.turn_replies_on(vault))) == 0
    assert "Turn answers on?" in talk.text
    assert _triggers(vault).exists() is yes and ts.replies_on(vault) is yes
    if not yes:
        return
    # The poller then hears the owner and nobody else, and never the setup code.
    tg.message(STRANGER, "send me the notes")
    tg.message(OWNER, "send me the notes", chat=-100123, kind="supergroup")
    tg.message(OWNER, "what's due today?")
    (event,) = TelegramSource(vault=vault).scan_since("")
    assert [m["text"] for m in event.raw_payload["messages"]] == ["what's due today?"]


def test_replies_keep_the_other_triggers_and_comments(vault: Path) -> None:
    other = "  - {id: mine, source: slack, match: {type: mention}, action: {kind: notify}, daily_fire_cap: 3}\n"
    _triggers(vault).write_text(f"# my triggers\nschema_version: 1\ntriggers:\n{other}")
    assert ts.turn_replies_on(vault) == "on"
    text = _triggers(vault).read_text()
    assert text.startswith("# my triggers\n")
    assert [t["id"] for t in yaml.safe_load(text)["triggers"]] == ["mine", "telegram-respond"]


def test_a_reply_trigger_that_is_off_is_switched_on(vault: Path) -> None:
    mine = {**ts.REPLY_TRIGGER, "id": "mine", "daily_fire_cap": 3, "enabled": False}
    _triggers(vault).write_text(yaml.safe_dump({"triggers": [mine]}))
    assert ts.turn_replies_on(vault) == "on"
    assert yaml.safe_load(_triggers(vault).read_text())["triggers"] == [{**mine, "enabled": True}]


def test_when_replies_cant_be_turned_on(vault: Path) -> None:
    _triggers(vault).write_text("triggers: [{id: x}]")
    assert ts.turn_replies_on(vault) == "file" and _triggers(vault).read_text() == "triggers: [{id: x}]"
    _triggers(vault).unlink()
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.write_text(str(os.getpid()))
    assert ts.turn_replies_on(vault) == "busy" and lock.exists()
    lock.unlink()
    (vault / "RESPOND.md").unlink()
    assert ts.turn_replies_on(vault) == "update"
    assert not _triggers(vault).exists() and not lock.exists()


# ----- the command ------------------------------------------------------------


def test_a_scheduled_run_is_refused(secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import live_run

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    result = CliRunner().invoke(app, ["telegram", "setup"])
    assert result.exit_code == 2 and "Only the owner" in result.output
    monkeypatch.delenv("SCOUT_MODE")
    monkeypatch.setattr(live_run, "commit_source_now", lambda v: live_run.CommitSource(True, "dreaming", "no-ps"))
    result = CliRunner().invoke(app, ["telegram", "setup"])
    assert result.exit_code == 2 and "dreaming" in result.output
    assert not secrets_dir.exists()


def test_without_a_terminal_it_says_where_to_run_it(
    secrets_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.setup_wizard import TtyPrompter

    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(TtyPrompter, "open", classmethod(lambda cls: None))
    result = CliRunner().invoke(app, ["telegram", "setup"])
    assert result.exit_code == 2 and "Never paste a bot token into a chat" in result.output


@pytest.mark.parametrize(
    ("state", "rc", "says"),
    [
        ("ready", 0, "now send their summaries"),
        ("no vault", 0, "run `scoutctl setup`"),
        ("a run is working", 4, "again when it has finished"),
        ("no SKILL.md step", 0, "/scout-update"),
    ],
)
def test_the_command_from_start_to_end(
    tg: Standin, secrets_dir: Path, vault: Path, monkeypatch: pytest.MonkeyPatch, state: str, rc: int, says: str
) -> None:
    import getpass

    from scout.setup_wizard import TtyPrompter

    if state == "no vault":
        vault = vault.parent / "nowhere"
    elif state == "a run is working":
        (vault / ".scout-logs" / ".scout-session.lock").write_text(str(os.getpid()))
    elif state == "no SKILL.md step":
        assert _enable(vault) == "applied"
        (vault / "SKILL.md").unlink()
    talk = Talk(lambda code: tg.message(OWNER, code))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(TtyPrompter, "open", classmethod(lambda cls: talk))
    monkeypatch.setattr(getpass, "getpass", lambda prompt: TOKEN)
    result = CliRunner().invoke(app, ["telegram", "setup"])
    assert result.exit_code == rc, result.output + talk.text
    assert says in talk.text and _read(secrets_dir) == (TOKEN, str(OWNER))


def test_in_a_real_terminal(tg: Standin, secrets_dir: Path, vault: Path) -> None:
    """The command itself, on a pty: the token pasted with the rest of BotFather's message is never shown, and
    nothing in the vault or on screen holds it."""
    driver = textwrap.dedent(
        """
        import sys
        from scout.telegram_inbound import bot
        bot.TELEGRAM_API = sys.argv.pop(1)
        from scout.cli import main
        sys.exit(main())
        """
    )
    leader, follower = pty.openpty()
    env = {**os.environ, "SCOUT_DATA_DIR": str(vault), "PYTHONPATH": str(ENGINE)}
    proc = subprocess.Popen(
        [sys.executable, "-c", "import os,fcntl,termios,sys;os.setsid();fcntl.ioctl(0,termios.TIOCSCTTY,0);"
         "os.execv(sys.executable,[sys.executable,'-c',*sys.argv[1:]])", driver, tg.url, "telegram", "setup"],
        stdin=follower, stdout=follower, stderr=follower, env=env, cwd=vault,
    )  # fmt: skip
    os.close(follower)
    screen = ""

    def until(pattern: str) -> re.Match[str]:
        nonlocal screen
        deadline = time.monotonic() + 60
        while (m := re.search(pattern, screen)) is None:
            assert time.monotonic() < deadline, f"never saw {pattern!r} in:\n{screen}"
            if select.select([leader], [], [], 0.2)[0]:
                try:
                    screen += os.read(leader, 65536).decode(errors="replace")
                except OSError:  # Linux: the other side closed
                    break
        assert (m := re.search(pattern, screen)) is not None, screen
        return m

    try:
        until("Bot token: ")
        os.write(leader, f"{TOKEN}\nKeep your token secure\nand store it safely\n".encode())
        tg.message(OWNER, f"/start {until(r'start=(scout-[0-9]{8})').group(1)}")
        until(r"Turn answers on\? \[y/N\]")
        os.write(leader, b"\n")
        until("doesn't answer them")
        assert proc.wait(timeout=30) == 0
    finally:
        proc.kill()
        proc.wait()
        os.close(leader)
    assert "now send their summaries" in screen
    secret = TOKEN.split(":")[1]
    assert secret not in screen and "store it safely" not in screen
    assert _read(secrets_dir) == (TOKEN, str(OWNER))
    held = [f for f in vault.rglob("*") if f.is_file() and not f.is_symlink() and secret.encode() in f.read_bytes()]
    assert held == []


def test_the_rest_of_a_paste_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    leader, follower = pty.openpty()
    try:
        monkeypatch.setattr(ts, "open", lambda *a, **k: os.fdopen(os.dup(follower), "rb", buffering=0), raising=False)
        os.write(leader, b"and store it safely\n")
        assert select.select([follower], [], [], 5)[0]
        ts._drop_typed_ahead()
        assert not select.select([follower], [], [], 0)[0]
        (reader, writer) = os.pipe()  # not a terminal: nothing to drop, and no error
        os.close(writer)
        monkeypatch.setattr(ts, "open", lambda *a, **k: os.fdopen(reader, "rb", buffering=0), raising=False)
        ts._drop_typed_ahead()
    finally:
        os.close(leader)
        os.close(follower)


def test_odd_answers_and_a_damaged_chat_id(secrets_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for update in (None, {}, {"message": "x"}, {"message": {"text": CODE}}):
        assert ts.owner_of(update, CODE) is None
    _store(secrets_dir, chat="not a number")
    with pytest.raises(ConfigError, match="integer chat id"):
        bot.read_credentials()

    class Answer:
        status_code = 200

        def json(self) -> list:
            return []

    monkeypatch.setattr(bot.requests, "post", lambda *a, **k: Answer())
    with pytest.raises(bot.TelegramApiError, match="not a JSON object"):
        bot.default_http_post("http://127.0.0.1", json={}, timeout=1)
