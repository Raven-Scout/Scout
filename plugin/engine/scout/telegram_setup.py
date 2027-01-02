"""`scoutctl telegram setup`: connect Scout to a Telegram bot in a few guided steps.

The owner makes a bot with @BotFather and pastes its token (never shown, never an argument). Scout checks the bot,
shows a link that carries a one-time code, and takes as the owner's chat only the private chat that sends that code
back: a stranger who finds the bot first can't be mistaken for the owner. A test message goes out, and only when
Telegram accepts it are the two secret files written (``~/.scout-secrets/``, mode 600). Last, the ``telegram``
connector is turned on in the vault, so runs send their summaries there.

Replies are off unless the owner says yes to the last question, whose default is No: the answer adds the
``source: telegram`` trigger of telegram-setup.md §8, which reads only that same private chat. Nothing here prints,
logs or raises the token; every call goes through :mod:`scout.telegram_inbound.bot`, which scrubs its errors.
"""

from __future__ import annotations

import getpass
import re
import secrets
import stat
import sys
import tempfile
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from scout import safe_write
from scout.errors import ConfigError
from scout.scripts import notify_telegram
from scout.setup_wizard import Prompter, strip_controls
from scout.telegram_inbound import bot
from scout.telegram_inbound.classify import SETUP_CODE_PREFIX
from scout.telegram_inbound.ledger import Ledger, ledger_dir
from scout.yaml_safe import load_yaml

TOKEN_FILE = "telegram-bot-token"
CHAT_FILE = "telegram-chat-id"
CONNECTOR = "telegram"

_TOKEN_RE = re.compile(r"(?<!\w)(\d{6,}):[A-Za-z0-9_-]{30,}(?![\w-])")
_USERNAME_RE = re.compile(r"[A-Za-z0-9_]{3,64}")
_CODE_DIGITS = 8  # digits only: easy to type on a phone, and never a word the owner might send Scout

TOKEN_TRIES = 3
WAIT_S = 300.0  # how long one wait for the code lasts
LONG_POLL_S = 20
RETRY_S = 3.0

TEST_MESSAGE = "Scout is connected to this chat. Summaries of its runs will arrive here."

NOTHING_SAVED = "Stopped. Nothing was saved."
ONLY_SENDS = "Scout only sends messages for now; it doesn't answer them."


class SetupStopped(Exception):
    """Setup can't go on. The message is for the owner and never holds the token."""


def _read_hidden(prompt: str) -> str:
    """The pasted token, never echoed: where the terminal can't hide it, refuse instead of showing it."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            pasted = getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise SetupStopped(
                "This terminal can't hide what you paste, so Scout won't ask for the token here."
            ) from None
    _drop_typed_ahead()
    return pasted


def _drop_typed_ahead() -> None:
    """Forget the rest of a paste of several lines (BotFather's whole message): it must not answer, or be echoed
    by, the next question."""
    try:
        import termios

        with open("/dev/tty", "rb", buffering=0) as tty:
            time.sleep(0.05)
            termios.tcflush(tty, termios.TCIFLUSH)
    except (ImportError, OSError, ValueError):
        pass
    except Exception as e:  # termios.error isn't an OSError
        if type(e).__name__ != "error":
            raise


@dataclass
class Deps:
    """Every outside effect, so tests need no terminal and no network."""

    enable: Callable[[], tuple[str, str]]  # turn the connector on in the vault: (status, message)
    answer: Callable[[], str]  # turn replies on in the vault: "on", or why not (REPLY_PROBLEMS)
    http_post: bot.HttpPost = bot.default_http_post
    read_hidden: Callable[[str], str] = _read_hidden
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic
    new_code: Callable[[], str] = field(
        default=lambda: SETUP_CODE_PREFIX + "".join(secrets.choice("0123456789") for _ in range(_CODE_DIGITS))
    )


@dataclass(frozen=True)
class BotInfo:
    token: str = field(repr=False)
    username: str = ""

    @property
    def id(self) -> str:
        return bot_id(self.token)


def bot_id(token: str) -> str:
    """The bot's public number: the part of its token before the colon."""
    return token.partition(":")[0]


def find_token(pasted: str) -> str | None:
    """The bot token in ``pasted`` (the token alone, or BotFather's line around it), or None."""
    m = _TOKEN_RE.search(pasted)
    return m.group(0) if m else None


# ----- Telegram --------------------------------------------------------------


def check_bot(token: str, http_post: bot.HttpPost) -> BotInfo:
    """The bot behind ``token``. :class:`SetupStopped` when Telegram refuses it or another program reads it;
    ``TelegramApiError`` when Telegram can't be reached."""
    me = bot.call("getMe", {}, token=token, http_post=http_post)
    username = me.get("username") if isinstance(me, dict) else None
    if not isinstance(username, str) or not _USERNAME_RE.fullmatch(username):
        raise SetupStopped("Telegram answered, but not with a bot. Check the token with @BotFather.")
    hook = bot.call("getWebhookInfo", {}, token=token, http_post=http_post)
    if isinstance(hook, dict) and hook.get("url"):
        raise SetupStopped(
            f"@{username} already works for another program, which gets its messages. Make a new bot for Scout."
        )
    return BotInfo(token, username)


def owner_of(update: Any, code: str) -> tuple[int, str] | None:
    """``(chat id, name)`` when ``update`` is ``code`` sent by a person in their own private chat with the bot."""
    message = update.get("message") if isinstance(update, dict) else None
    if not isinstance(message, dict):
        return None
    chat, sender = message.get("chat"), message.get("from")
    if not isinstance(chat, dict) or not isinstance(sender, dict) or "forward_origin" in message:
        return None
    chat_id = chat.get("id")
    if type(chat_id) is not int or chat_id <= 0 or chat.get("type") != "private":
        return None
    if sender.get("id") != chat_id or sender.get("is_bot"):
        return None
    words = str(message.get("text") or "").casefold().split()
    if words not in ([code], ["/start", code]):
        return None
    name = " ".join(str(sender[k]) for k in ("first_name", "last_name") if sender.get(k))
    return chat_id, strip_controls(name).strip() or "you"


def wait_for_owner(info: BotInfo, code: str, deps: Deps, *, keep: bool) -> tuple[int, str] | None:
    """Wait up to :data:`WAIT_S` for the owner's code; None when it didn't come.

    ``keep``: Scout already answers this bot's messages, so none is confirmed here (Telegram would drop it before
    Scout's own check reads it). Otherwise nobody else reads them, and they are confirmed as they are passed over.
    """
    offset = 0
    deadline = deps.clock() + WAIT_S
    while (left := deadline - deps.clock()) > 0:
        try:
            updates = bot.get_updates(
                token=info.token, offset=offset, http_post=deps.http_post, wait=max(1, min(LONG_POLL_S, int(left)))
            )
        except bot.TelegramApiError as e:
            if e.status in (401, 404):
                raise SetupStopped("Telegram no longer accepts this token. Get a new one from @BotFather.") from None
            deps.sleep(RETRY_S)  # a dropped connection, or another reader (409): the code is still there
            continue
        ids = [u["update_id"] for u in updates if isinstance(u, dict) and isinstance(u.get("update_id"), int)]
        owner = next((o for u in updates if (o := owner_of(u, code)) is not None), None)
        if ids and not keep:
            offset = max(offset, max(ids) + 1)
        if owner is not None:
            if not keep:
                _confirm(info, offset, deps)
            return owner
        if updates and keep:
            deps.sleep(RETRY_S)  # they come back at once, unconfirmed: don't spin
    return None


def _confirm(info: BotInfo, offset: int, deps: Deps) -> None:
    """Drop the code from Telegram's queue, so it isn't read as a message if replies are turned on later."""
    try:
        bot.get_updates(token=info.token, offset=offset, http_post=deps.http_post)
    except bot.TelegramApiError:
        pass  # it expires within a day, and is_cheap skips it


def send_test(info: BotInfo, chat_id: int, deps: Deps) -> None:
    payload = {"chat_id": chat_id, "text": TEST_MESSAGE, "disable_notification": False}
    bot.call("sendMessage", payload, token=info.token, http_post=deps.http_post)


# ----- what is kept ----------------------------------------------------------


def _stored(name: str) -> str | None:
    try:
        return notify_telegram._read_secret(name)
    except (ConfigError, OSError, UnicodeDecodeError):
        return None


def secrets_folder(vault: Path) -> Path:
    """The secrets folder, made private. Refused inside the vault, which is saved in git and may be shared."""
    folder = notify_telegram.secrets_dir()
    real, root = folder.resolve(), vault.resolve()
    if real == root or root in real.parents:
        raise SetupStopped(f"{folder} is inside your Scout folder, where a token must never go.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if stat.S_IMODE(folder.stat().st_mode) & 0o077:
        folder.chmod(0o700)
    return folder


def save(info: BotInfo, chat_id: int, vault: Path) -> None:
    """Write both secrets (mode 600, each replaced whole). For a different bot, first set aside what the vault
    recorded for the old one: its message numbers and its place in the queue mean nothing to the new bot."""
    folder = secrets_folder(vault)

    def write() -> None:
        safe_write.atomic_write_text(folder / CHAT_FILE, str(chat_id), mode=0o600)
        safe_write.atomic_write_text(folder / TOKEN_FILE, info.token, mode=0o600)

    old = _stored(TOKEN_FILE)
    if not ledger_dir(vault).is_dir() or (old is not None and bot_id(old) == info.id):
        write()
        return
    ledger = Ledger(vault)
    with ledger.locked():
        ledger.set_aside()
        write()


def replies_on(vault: Path) -> bool:
    """Whether an enabled trigger answers Telegram messages. A trigger file that can't be read counts as yes."""
    from scout.triggers.config import load_triggers, triggers_path

    path = triggers_path(vault)
    if not path.exists():
        return False
    try:
        return any(t.enabled and t.source == "telegram" for t in load_triggers(path))
    except (ConfigError, OSError, UnicodeDecodeError):
        return True


REPLY_TRIGGER: dict[str, Any] = {
    "id": "telegram-respond",
    "source": "telegram",
    "match": {"type": "message"},
    "action": {"kind": "run_skill", "skill": "scout-respond", "runner": "run-respond.sh"},
    "daily_fire_cap": 20,
    "cooldown_seconds": 600,
}
REPLY_PROBLEMS = {
    "busy": "A Scout run is working right now, so answers aren't on yet. Run this again when it has finished.",
    "update": "Your Scout folder is missing the part that answers. Run /scout-update in Claude Code, then this again.",
    "file": "Scout couldn't change .scout-state/triggers.yaml, so answers stay off. `scoutctl trigger validate` says "
    "what is wrong with it.",
}


def turn_replies_on(vault: Path) -> str:
    """Add :data:`REPLY_TRIGGER` to the vault's triggers.yaml, or switch on a Telegram trigger that is there but off.
    ``on``, or a key of :data:`REPLY_PROBLEMS` with the file left as it was.

    Under the session lock: a run puts its trigger file back as it ends, which would undo a change made meanwhile.
    """
    from scout.scripts.bootstrap_lock import LockBusyError, acquire_lock, release_lock

    if not (vault / "RESPOND.md").is_file() or not (vault / "run-respond.sh").is_file():
        return "update"
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        acquire_lock(lock)
    except LockBusyError:
        return "busy"
    try:
        _write_reply_trigger(vault)
    except (ConfigError, OSError, ValueError, yaml.YAMLError):
        return "file"
    finally:
        release_lock(lock)
    return "on"


def _write_reply_trigger(vault: Path) -> None:
    from scout.scripts.bootstrap import _dump_keeping_comments
    from scout.triggers.config import TRIGGERS_FILENAME, load_triggers, triggers_path

    path = triggers_path(vault)
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if text:
        load_triggers(path)  # never build on a file Scout can't use
    data = load_yaml(text) or {"schema_version": 1}
    triggers = list(data.get("triggers") or [])
    off = [i for i, t in enumerate(triggers) if t["source"] == "telegram"]
    if off:
        triggers[off[0]] = {**triggers[off[0]], "enabled": True}
    else:
        triggers.append(REPLY_TRIGGER)
    data["triggers"] = triggers
    new = _dump_keeping_comments(text, data)
    with tempfile.TemporaryDirectory() as tmp:  # what Scout will read must load before it goes in
        trial = Path(tmp) / TRIGGERS_FILENAME
        safe_write.atomic_write_text(trial, new)
        load_triggers(trial)
    path.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(path, new)


# ----- the steps -------------------------------------------------------------


def _unreachable(e: bot.TelegramApiError) -> str:
    if e.status == 429:
        return "Telegram asks Scout to slow down. Wait a few minutes, then run this again."
    if e.status is not None and e.status >= 500:
        return "Telegram has a problem right now. Try again in a few minutes."
    return "Scout couldn't reach Telegram. Check your internet connection, then run this again."


def _ask_bot(p: Prompter, deps: Deps) -> BotInfo:
    p.say("Step 1 of 3: make a bot")
    p.say("  1. In Telegram, open https://t.me/BotFather and send /newbot")
    p.say("  2. Give it any name, then a username that ends in bot")
    p.say("  3. BotFather answers with a token, a long line like 123456789:AAE...")
    p.say("Copy the token and paste it here. It stays hidden, so you won't see it appear.")
    for attempt in range(1, TOKEN_TRIES + 1):
        token = find_token(deps.read_hidden("Bot token: "))
        if token is None:
            problem = "That isn't a bot token. Copy the whole line of numbers and letters, with the colon."
        else:
            try:
                return check_bot(token, deps.http_post)
            except bot.TelegramApiError as e:
                if e.status not in (401, 404):
                    raise
                problem = "Telegram doesn't know that token. Copy it again from BotFather's message."
        if attempt < TOKEN_TRIES:
            p.say(problem)
    raise SetupStopped(f"{problem} Then run this again.")


def _ask_chat(info: BotInfo, p: Prompter, deps: Deps, *, keep: bool) -> tuple[int, str]:
    p.say("")
    p.say("Step 2 of 3: show Scout which chat is yours")
    while True:
        code = deps.new_code()
        p.say(f"  Open this link and tap Start: https://t.me/{info.username}?start={code}")
        p.say(f"  Or, on your phone, open @{info.username} and send it this code: {code}")
        p.say("Waiting for it, up to 5 minutes. Press Ctrl-C to stop.")
        owner = wait_for_owner(info, code, deps, keep=keep)
        if owner is not None:
            return owner
        if not p.confirm("The code didn't arrive. Try again with a new one?", True):
            raise SetupStopped(NOTHING_SAVED)


def _enable(p: Prompter, deps: Deps) -> int:
    """Turn the connector on and say where the owner stands. Not being on yet is a failure only when it's an error."""
    status, message = deps.enable()
    if status in ("applied", "unchanged"):
        p.say("Done. Scout's runs now send their summaries to Telegram.")
    elif status == "not-chosen":
        p.say("Telegram is connected. Summaries still go only where your settings say: notify.wrap_channels in")
        p.say("scout-config.yaml leaves Telegram out. Add telegram there, then run /scout-update in Claude Code.")
    elif status == "no-vault":
        p.say("Telegram is ready. Scout itself isn't set up yet: run `scoutctl setup`, and turn Telegram on there.")
        return 0
    elif status == "busy":
        p.say("Telegram is connected, but a Scout run is working right now, so its summaries aren't on yet.")
        p.say("Run `scoutctl telegram setup` again when it has finished, and press Enter at the first question.")
        return 4
    elif status in ("deferred", "conflict"):
        p.say(
            "Telegram is connected. One step is left before summaries arrive: open Claude Code and run /scout-update."
        )
        p.say(f"  ({message})")
    else:
        p.say(f"Telegram is connected, but Scout couldn't turn its summaries on: {message}")
        return 1
    return 0


def _offer_replies(vault: Path, p: Prompter, deps: Deps, rc: int) -> None:
    """The last question, No by default. Not asked when replies are on, or when the vault isn't ready for them."""
    if replies_on(vault):
        p.say("Scout also answers messages you send it there.")
        return
    if rc != 0 or not (vault / "scout-config.yaml").exists():
        p.say(ONLY_SENDS)
        return
    p.say("")
    p.say("Scout can also answer messages you send it there, usually within about 5 minutes.")
    p.say("Each answer is a Claude run on your plan, at most 20 a day.")
    if not p.confirm("Turn answers on?", False):
        p.say(f"{ONLY_SENDS} Run this again to change that.")
        return
    result = deps.answer()
    p.say("Answers are on. Send your bot a message to try it." if result == "on" else REPLY_PROBLEMS[result])


def _again(vault: Path, p: Prompter, deps: Deps) -> int | None:
    """Already set up: offer a test instead of starting over. None means start over (or not set up)."""
    token, chat = _stored(TOKEN_FILE), _stored(CHAT_FILE)
    if token is None or chat is None:
        return None
    if notify_telegram.target_surface(chat) != notify_telegram.PRIVATE_CHAT:
        p.say("Scout now sends to a Telegram group or channel. Going on replaces it with your own private chat.")
        return None
    if find_token(token) != token:
        return None
    try:
        info = check_bot(token, deps.http_post)
    except bot.TelegramApiError as e:
        if e.status not in (401, 404):
            raise
        p.say("Scout has a bot token, but Telegram no longer accepts it. Let's connect again.")
        return None
    except SetupStopped as e:
        p.say(str(e))
        return None
    p.say(f"Scout is already connected to @{info.username}.")
    if not p.confirm("Keep it and send a test message?", True):
        return None
    try:
        send_test(info, int(chat), deps)
    except bot.TelegramApiError as e:
        if e.status not in (400, 403):
            raise
        p.say("Telegram wouldn't deliver it: the chat is closed or the bot is blocked. Let's connect again.")
        return None
    p.say("Test message sent. Look for it in Telegram.")
    rc = _enable(p, deps)
    _offer_replies(vault, p, deps, rc)
    return rc


def run(vault: Path, p: Prompter, deps: Deps) -> int:
    """The whole guided setup. 0 connected, 1 stopped or failed, 4 connected but a run holds the vault."""
    saved = False
    try:
        if (code := _again(vault, p, deps)) is not None:
            return code
        secrets_folder(vault)  # refuse a bad place before asking for anything
        info = _ask_bot(p, deps)
        p.say(f"Found your bot: @{info.username}")
        old = _stored(TOKEN_FILE)
        keep = old is not None and bot_id(old) == info.id and replies_on(vault)
        chat_id, name = _ask_chat(info, p, deps, keep=keep)
        p.say(f"Got it, {name}. Only this private chat can reach Scout; anyone else's messages are ignored.")
        p.say("")
        p.say("Step 3 of 3: test it and turn it on")
        send_test(info, chat_id, deps)
        p.say("Test message sent. Look for it in Telegram.")
        save(info, chat_id, vault)
        saved = True
        rc = _enable(p, deps)
        _offer_replies(vault, p, deps, rc)
        return rc
    except SetupStopped as e:
        p.say(str(e))
    except bot.TelegramApiError as e:
        p.say(_unreachable(e))
    except OSError as e:
        p.say(
            f"Scout couldn't save the connection: {e.strerror or type(e).__name__}. Check {e.filename or 'the disk'}."
        )
    except (KeyboardInterrupt, EOFError):
        p.say("")
        p.say("Stopped. The connection was saved." if saved else NOTHING_SAVED)
    return 1


def summaries_state(vault: Path, *, plugin_root: Path, plugin_version: str) -> tuple[str, str]:
    """With the connector on, whether runs really send there: ``applied``, ``not-chosen`` (``notify.wrap_channels``
    leaves Telegram out) or ``deferred`` (the instructions runs read don't have the step yet)."""
    from scout.scripts.bootstrap import config_from_vault

    channels = config_from_vault(vault, plugin_root=plugin_root, plugin_version=plugin_version).wrap_channels
    if channels is not None and CONNECTOR not in channels:
        return "not-chosen", ""
    try:
        told = "scoutctl notify telegram" in (vault / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        told = False
    return ("applied", "") if told else ("deferred", "SKILL.md doesn't have the Telegram step yet")


def refused_in_run(vault: Path, env: dict[str, str]) -> str | None:
    """Why this caller isn't the owner (a run could otherwise point Scout at another chat), or None."""
    from scout.kb import live_run
    from scout.scripts.privacy_migrate import headless_reason

    if (why := headless_reason(env)) is not None:
        return why
    # Whatever its environment says (a run can `env -u SCOUT_MODE`): is a scheduled run the caller?
    src = live_run.commit_source_now(vault)
    if src is not None and src.runs:
        return f"this command runs inside a scheduled run ({src.mode}, by {src.by})"
    return None


def main(vault: Path, env: dict[str, str], *, plugin_root: Path, plugin_version: str) -> int:
    """``scoutctl telegram setup``. Exit 2: a scheduled run, or no terminal to ask on."""
    from scout.scripts.custom_connector_ops import enable_builtin
    from scout.setup_wizard import TtyPrompter

    if (why := refused_in_run(vault, env)) is not None:
        print(f"refused: {why}. Only the owner may connect Telegram; nothing was changed.", file=sys.stderr)
        return 2
    prompter = TtyPrompter.open()
    if prompter is None:
        print(
            "scoutctl telegram setup needs a terminal to ask in. Open one and run it there. "
            "Never paste a bot token into a chat.",
            file=sys.stderr,
        )
        return 2

    def enable() -> tuple[str, str]:
        if not (vault / "scout-config.yaml").exists():
            return "no-vault", ""
        out = enable_builtin(vault, CONNECTOR, plugin_root=plugin_root, plugin_version=plugin_version)
        if out.status not in ("applied", "unchanged"):
            return out.status, out.message
        return summaries_state(vault, plugin_root=plugin_root, plugin_version=plugin_version)

    return run(vault, prompter, Deps(enable=enable, answer=lambda: turn_replies_on(vault)))
