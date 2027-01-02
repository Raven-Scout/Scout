"""The desktop notice that a briefing is ready (``scoutctl notify briefing``), for someone with no chat app connected.

``run-scout.sh`` calls it after a session that ended well, outside the run's sandbox. It says something only when
:func:`why_not` finds no reason to stay quiet, and shows the day's first few 🔴, then 🟡 tasks by title.

**A notice shows on a locked screen and on a shared one, so no private note may reach it.** A task that names a private
note, or has one behind it (:mod:`scout.item_privacy`), is left out, and nothing says that one was. When that can't be
checked, no title is shown at all. There is no setting that turns this off.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass
from pathlib import Path

from scout import config, paths, typed_config
from scout.action_items.parser import CHECKBOX_OPEN, ActionItem, parse_lines
from scout.action_items.stale import _SNOOZE_RE
from scout.action_items.titles import plain_title
from scout.item_privacy import ItemPrivacy, block_of

TITLE = "Scout: your briefing is ready"
NO_ITEMS = "Open today's list to read it."
TOP = 3
ITEM_MAX = 80


@dataclass(frozen=True)
class Notice:
    title: str
    body: str
    shown: int  # how many tasks the body names


def daily_file(vault: Path) -> Path:
    return paths.action_items_dir(vault) / f"action-items-{config.today(vault).isoformat()}.md"


def _chat_gets_the_wrap(vault: Path) -> bool:
    """Whether a run's wrap-up goes to Slack or Telegram, by the rule that assembles the brain files."""
    from scout.scripts.connector_probes import normalize_connector_keys
    from scout.scripts.phase_assembly import WRAP_CHANNELS, parse_wrap_channels

    cfg = typed_config.load(vault)
    enabled = normalize_connector_keys({c for c in cfg.get_list("connectors.enabled") if isinstance(c, str)})
    try:
        chosen = parse_wrap_channels(cfg.get_optional_list("notify.wrap_channels"))
    except ValueError:
        chosen = None  # a choice that can't be read stops the assembly, so the brain files still have every channel
    return bool(enabled & (chosen if chosen is not None else set(WRAP_CHANNELS)))


def why_not(vault: Path, *, mode: str | None, started: float) -> str | None:
    """Why this run gets no notice, or None when it gets one."""
    from scout.action_items.materialize import _BANNER
    from scout.agent_runtimes.limits import slot_kind

    if slot_kind(vault, mode) != "briefing":
        return "not a briefing"
    choice = typed_config.load(vault).get_str("notify.desktop_briefing")
    if choice == "never":
        return "notify.desktop_briefing is never"
    if choice == "auto" and _chat_gets_the_wrap(vault):
        return "the wrap-up goes to a chat app"
    daily = daily_file(vault)
    try:
        written = daily.stat().st_mtime >= started
        text = daily.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "today's list isn't there"
    if not written:
        return "this run didn't write today's list"
    # The list yesterday's was copied into, before a briefing wrote it; the ids step after the run touches it too.
    if _BANNER.split(" — ", 1)[0] in text:
        return "today's list is still yesterday's, carried forward"
    return None


def _snoozed(block: list[str], today: _dt.date) -> bool:
    return any(day > today.isoformat() for line in block for day in _SNOOZE_RE.findall(line))


def top_titles(daily: Path, vault: Path) -> list[str]:
    """The titles the notice may show. Raises when a note's privacy can't be read: the caller then shows none."""
    lines = daily.read_text(encoding="utf-8").splitlines()
    today = config.today(vault)
    open_items = [i for i in parse_lines(lines) if i.status != "done" and CHECKBOX_OPEN.match(i.raw_line)]
    ranked: list[ActionItem] = []
    for emoji in ("🔴", "🟡"):
        ranked += sorted((i for i in open_items if i.section.startswith(emoji)), key=lambda i: i.line_number)
    privacy = ItemPrivacy(vault, daily, lines)
    titles: list[str] = []
    for item in ranked:
        title = plain_title(item.raw_line, limit=ITEM_MAX)
        if not title or _snoozed(block_of(lines, item), today) or privacy.private(item):
            continue
        # Once more on the words as shown: taking markup out can join up a private note's name.
        if privacy.names_private(title):
            continue
        titles.append(title)
        if len(titles) == TOP:
            break
    return titles


def compose(vault: Path) -> Notice:
    try:
        titles = top_titles(daily_file(vault), vault)
    except Exception:  # noqa: BLE001 - what can't be checked isn't shown
        titles = []
    return Notice(TITLE, "\n".join(f"• {t}" for t in titles) or NO_ITEMS, len(titles))
