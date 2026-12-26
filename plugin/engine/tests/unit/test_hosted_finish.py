"""`scoutctl hosted finish`: the checks of what the agent wrote, and the posts made from it."""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import safe_write
from scout.cli import app
from tests.unit import test_hosted_prepare as prepared
from tests.unit.test_hosted_prepare import KB, PLUGIN_ROOT, _config, _contents, _day, _git, _json, _prepare

LIMIT = 7500
BRIEFING = "Not read: github (every search was refused), and Linear: no tools for it.\n\n## 💡 Focus\n\n- **Pay**\n"
SOURCES: dict[str, Any] = {
    "slack": {"status": "read", "reason": ""},
    "github": {"status": "failed", "reason": "every search was refused"},
    "linear": {"status": "not_connected", "reason": "no tools for it"},
}
ACTIONS = f"""\
# Action list — {_day(0)}

Continues the list of {_day(1)}.

## 🔴 Urgent

- [ ] [#INVOICE] **Pay the invoice** — Sam waits
  - Refs: [[people/sam]] · PROJ-3026

## 🅿️ Parked

## 🐾 Personal

- [ ] **Buy a gift** (new) — for Priya
"""


@pytest.fixture(scope="module")
def after_prepare(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """The notes, and the output folder after prepare with three files that pass. Made once: prepare takes seconds."""
    root = tmp_path_factory.mktemp("prepared")
    with pytest.MonkeyPatch.context() as patch:
        prepared.make_python3(root, patch)
        prepared._all(prepared.make_vault(root / "notes"), root / "out folder")
        _files(root / "out folder")
        yield root


@pytest.fixture
def vault(after_prepare: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(after_prepare / "notes", tmp_path / "notes"))


@pytest.fixture
def out(after_prepare: Path, tmp_path: Path) -> Path:
    return Path(shutil.copytree(after_prepare / "out folder", tmp_path / "out folder"))


def _files(out: Path, *, briefing: str = BRIEFING, actions: str = ACTIONS, sources: object = SOURCES) -> None:
    (out / "briefing.md").write_text(briefing, encoding="utf-8")
    (out / "actions.md").write_text(actions, encoding="utf-8")
    (out / "sources.json").write_text(json.dumps(sources), encoding="utf-8")


def _finish(vault: Path | str, out: Path | str, *, trial: bool = True) -> dict[str, Any]:
    argv = ["hosted", "finish", "--out", str(out), *(["--trial"] if trial else [])]
    result = CliRunner().invoke(app, argv, env={"SCOUT_DATA_DIR": str(vault)})
    line = result.stdout.removesuffix("\n")
    assert "\n" not in line and "Traceback" not in result.output, result.output
    answer = json.loads(line)
    assert set(answer) == {"ok", "step", "next", "message"}
    assert answer["step"] == "finish" and answer["next"] is None and answer["message"]
    assert result.exit_code == (0 if answer["ok"] else 2)
    assert "report" not in answer["message"], "the agent posts a message: SKILL.md doesn't say what reporting is"
    return dict(answer)


def _refused(vault: Path | str, out: Path | str, *, trial: bool = True) -> str:
    answer = _finish(vault, out, trial=trial)
    assert answer["ok"] is False
    assert not list(Path(out).glob("posts/*")), "a refusal leaves nothing to post"
    assert "unexpected error" not in answer["message"], answer["message"]
    return str(answer["message"])


def _posts(vault: Path, out: Path) -> list[str]:
    answer = _finish(vault, out)
    assert answer["ok"], answer["message"]
    files = sorted((out / "posts").iterdir())
    assert [p.name for p in files] == [f"{n:02}.md" for n in range(1, len(files) + 1)]
    posts = [p.read_bytes().decode("utf-8") for p in files]
    assert len(posts) <= 15 and all(0 < len(post) <= LIMIT for post in posts)
    return posts


def _list_posts(vault: Path, out: Path, actions: str) -> list[str]:
    """The posts that hold ``actions``, without the line about the notes, after a check that nothing is lost."""
    _files(out, actions=actions)
    _, *posts = _posts(vault, out)
    before, _, last = posts[-1].rpartition("Notes: ")
    assert last
    posts = [*posts[:-1], before.rstrip("\n")]
    lines = [line for post in posts for line in post.split("\n") if line.strip()]
    assert lines == [line for line in actions.split("\n") if line.strip()]
    return posts


# --- the posts ------------------------------------------------------------------------------------------------


def test_the_briefing_comes_first_and_the_last_post_ends_with_the_notes_version(vault: Path, out: Path) -> None:
    head = _git(vault, "rev-parse", "HEAD").strip()
    for _ in range(2):
        first, second = _posts(vault, out)
        assert first == BRIEFING.strip() and second.startswith(ACTIONS.strip())
        last = second.splitlines()[-1]
        assert head[:12] in last and "Europe/Prague" in last
        assert _json(out / "run.json")["notes_committed_at"][:16].replace("T", " ") in last
    assert _git(vault, "status", "--porcelain", "--ignored") == "!! .scout-cache/\n"


def test_a_run_without_connectors_has_empty_sources(vault: Path, tmp_path: Path) -> None:
    _config("[slack, github, linear, granola]", "[]")(vault)
    prepared._all(vault, tmp_path / "out")
    _files(tmp_path / "out", briefing="From the notes alone.", sources={})
    assert len(_posts(vault, tmp_path / "out")) == 2


def _items(count: int, size: int) -> list[str]:
    heads = [f"- [ ] **Item {n}** — " for n in range(count)]
    return [f"{head}{'x' * (size - len(head) - 16)}\n  - Refs: OPS-1" for head in heads]


def test_a_long_list_is_split_between_items(vault: Path, out: Path) -> None:
    items = _items(12, 1500)
    sections = ["\n".join(items[:5]), "\n".join(items[5:])]
    actions = f"# List\n\n- [ ] [#INVOICE] **Pay**\n\n## 🔴 Urgent\n\n{sections[0]}\n\n## 🟡 To Do\n\n{sections[1]}\n"
    posts = _list_posts(vault, out, actions)
    assert len(posts) == 3
    assert all(sum(item in post for post in posts) == 1 for item in items)


@pytest.mark.parametrize(
    "heading",
    [
        "## 🟡 To Do\n\n",
        "## 🟡 To Do\n",
        "## 🟡 To Do\n\n### This week\n\n",
        "## 🟡 To Do\n\nIn the order of their dates.\n\n",
    ],
)
def test_a_heading_stays_with_its_first_item(vault: Path, out: Path, heading: str) -> None:
    """The first post has room for the heading, and none for the item under it."""
    first, second = _items(2, 7300)
    posts = _list_posts(vault, out, f"- [ ] [#INVOICE] **Pay**\n{first}\n\n{heading}{second}\n")
    assert len(posts) == 2 and posts[1].startswith(heading.strip()) and second in posts[1]


ODD_ITEMS = {
    "a blank line inside": "- [ ] **One**\n\n  More about it.\n\n  - Refs: OPS-1",
    "a tab": "- [ ] **One**\n\t- Refs: OPS-1",
    "another list mark": "* [ ] **One**\n  * Refs: OPS-1",
    "a number": "1. **One**\n   - Refs: OPS-1",
    "an item in the item": "- [ ] **One**\n  - [ ] **Its part**\n    - Refs: OPS-1\n  - Refs: OPS-2",
    "a line separator": "- [ ] **One\u2028two**\x85\n  - Refs: OPS-1",
    "every item indented": " - [ ] **One**\n   - Refs: OPS-1",
}


@pytest.mark.parametrize("name", ODD_ITEMS)
def test_an_item_is_never_cut(vault: Path, out: Path, name: str) -> None:
    item = ODD_ITEMS[name]
    many = [item.replace("OPS-1", f"OPS-{n:04} {'x' * 700}") for n in range(30)]
    posts = _list_posts(vault, out, "## 🟡 To Do\n\n" + "\n".join(many) + "\n\n- [ ] [#INVOICE] **Pay**\n")
    assert len(posts) in (3, 4)
    assert all(sum(one in post for post in posts) == 1 for one in many)


@pytest.mark.parametrize("spare", [0, 1, 30, 200])
def test_the_line_about_the_notes_counts_too(vault: Path, out: Path, spare: int) -> None:
    pay = "- [ ] [#INVOICE] **Pay**\n"
    [item] = _items(1, LIMIT - len(pay) - spare)
    _files(out, actions=pay + item)
    posts = _posts(vault, out)
    assert len(posts) == (3 if spare < 200 else 2) and re.search(r"\nNotes: .+$", "\n" + posts[-1])
    assert "\n\n".join(posts[1:]).count("[#INVOICE]") == 1


def test_an_item_that_fills_a_post_is_posted(vault: Path, out: Path) -> None:
    [item] = _items(1, LIMIT)
    assert item in _list_posts(vault, out, f"- [ ] [#INVOICE] **Pay**\n{item}\n")


def test_windows_line_ends_and_a_byte_order_mark_are_no_problem(vault: Path, out: Path) -> None:
    for name in ("briefing.md", "actions.md", "sources.json"):
        path = out / name
        path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes().replace(b"\n", b"\r\n"))
    [daily] = (vault / "action-items").iterdir()
    daily.write_bytes(daily.read_bytes().replace(b"\n", b"\r\n"))
    first, second = _posts(vault, out)
    assert first == BRIEFING.strip() and ACTIONS.strip() in second and "\r" not in second


# --- what has to be corrected ---------------------------------------------------------------------------------


def _without(key: str) -> dict[str, Any]:
    return {k: v for k, v in SOURCES.items() if k != key}


def _github(**entry: object) -> dict[str, Any]:
    return {**SOURCES, "github": entry}


BIG = "- [ ] **Big one** — " + "x" * LIMIT
# What the agent wrote, and what the answer has to name.
WRONG: dict[str, tuple[dict[str, Any], tuple[str, ...]]] = {
    "a connector is missing": ({"sources": _without("slack")}, ("sources.json", "slack")),
    "a connector run.json lacks": ({"sources": {**SOURCES, "gmail": SOURCES["slack"]}}, ("gmail", "run.json")),
    "an unknown status": ({"sources": _github(status="ok", reason="x")}, ("github", "not_connected")),
    "a status that is a list": ({"sources": _github(status=["read"])}, ("github", "not_connected")),
    "no status": ({"sources": _github(reason="x")}, ("github", "not_connected")),
    "an entry that is text": ({"sources": {**SOURCES, "github": "failed"}}, ("github", "not_connected")),
    "failed without a reason": ({"sources": _github(status="failed", reason=" ")}, ("github", "reason")),
    "failed with a number": ({"sources": _github(status="failed", reason=5)}, ("github", "reason")),
    "not connected, no reason": ({"sources": _github(status="not_connected")}, ("github", "reason")),
    "a list of sources": ({"sources": ["slack"]}, ("sources.json", "object")),
    "an unread source": ({"briefing": "Not read: linear."}, ("600", "github")),
    "named too late": ({"briefing": "Not read: linear" + " x" * 292 + " github"}, ("600", "github")),
    "a long briefing": ({"briefing": BRIEFING + "x" * LIMIT}, ("briefing.md", "7,500")),
    "an item over the limit": ({"actions": ACTIONS + BIG}, ("Big one", "7,500")),
    "one with its lines": (
        {"actions": ACTIONS + "- [ ] **Big one**\n" + "  - Refs: OPS-1\n" * 500},
        ("Big one", "7,500"),
    ),
    "items under a line": (
        {"actions": f"{ACTIONS}## 🟢 Watching\n\nIn order:\n" + "  - [ ] **Part**\n" * 500 + "- [ ] **Next**\n"},
        ("“In order:”", "7,500", "indented under"),
    ),
    "too many posts": ({"actions": ACTIONS + "\n".join(_items(16, 7000))}, ("17 posts", "15")),
    "a dropped item": ({"actions": "- [ ] **Another**"}, ("[#INVOICE]", _day(1))),
    "a tag in another place": ({"actions": "- [ ] **Pay** [#INVOICE]"}, ("`- [ ] [#INVOICE]`",)),
    "a tag only mentioned": ({"actions": "- [ ] **Another**\n  - Refs: [#INVOICE]"}, ("[#INVOICE]",)),
    "an empty briefing": ({"briefing": " \n"}, ("briefing.md", "empty")),
    "an empty list": ({"actions": "\n"}, ("actions.md", "empty")),
    "a control character": ({"actions": ACTIONS + "\x00"}, ("actions.md", "control character")),
}


@pytest.mark.parametrize("name", WRONG)
def test_what_is_wrong_is_named(vault: Path, out: Path, name: str) -> None:
    written, named = WRONG[name]
    _files(out, **written)
    message = _refused(vault, out)
    assert all(text in message for text in named), message
    assert "1)" not in message, "only this is wrong"


# The start of a briefing, and what it does not say was not read. github and linear were not.
NOT_READ = {
    "Not read: github (refused), linear (no tools).": "",
    "Not read: github (HTTP 403. Refused twice.), linear (no tools).": "",
    "Not read: github (refused).\nNot read: linear (no tools).": "",
    "The notes are from yesterday. Not read: github, linear.": "",
    "**NOT READ:** _GitHub_, `Linear`": "",
    "- **Not read**: github, linear": "",
    "\n\nNot read: github; linear": "",
    "x " * 280 + "\nNot read: github, linear": "",
    "Nothing new on github. Nothing on linear today.": "github, linear",
    "Not read: github (refused). Nothing on linear today.": "linear",
    "Not read: github (refused)\nNothing on linear today.": "linear",
    "Not read: github (linear answered every search).": "linear",
    "Not read: github (see https://example.com/linear/status). Fine.": "linear",
    "Not read: github, see https://example.com/linear. No news.": "linear",
    "I have not read: github, linear": "github, linear",
    "Not read: githubs, my-github, github.com, linear2": "github, linear",
    "Not read:\ngithub, linear": "github, linear",
    "x " * 296 + "\nNot read: github, linear": "github, linear",
}


@pytest.mark.parametrize("text", NOT_READ)
def test_an_unread_source_has_to_stand_in_a_not_read_line(vault: Path, out: Path, text: str) -> None:
    _files(out, briefing=text)
    if keys := NOT_READ[text]:
        form = f"Not read: {', '.join(f'{key} (the reason)' for key in keys.split(', '))}."
        message = _refused(vault, out)
        assert f"don't say that {keys} could not be read" in message and form in message
        _files(out, briefing=form + "\n" + text)
    _posts(vault, out)


UNREADABLE: dict[str, tuple[Callable[[Path], object], str]] = {
    "missing": (lambda path: None, "isn't there"),
    "a folder": (lambda path: path.mkdir(), "isn't an ordinary file"),
    "a link": (lambda path: path.symlink_to(path.with_name("run.json")), "isn't an ordinary file"),
    "a pipe": (lambda path: os.mkfifo(path), "isn't an ordinary file"),
    "not UTF-8": (lambda path: path.write_bytes(b"caf\xe9"), "UTF-8"),
    "very large": (lambda path: path.write_bytes(b"x" * 1_000_001), "1 MB"),
}


@pytest.mark.parametrize("name", UNREADABLE)
@pytest.mark.parametrize("file", ["briefing.md", "actions.md", "sources.json"])
def test_a_file_that_cannot_be_read_is_named(vault: Path, out: Path, file: str, name: str) -> None:
    make, why = UNREADABLE[name]
    (out / file).unlink()
    make(out / file)
    message = _refused(vault, out)
    assert file in message and why in message and "1)" not in message, message


@pytest.mark.parametrize("text", ["", "{", "[" * 100_000, "9" * 5000, "NaN", '{"\\ud83d": {}}'])
def test_broken_json_is_one_sentence(vault: Path, out: Path, text: str) -> None:
    (out / "sources.json").write_text(text, encoding="utf-8")
    assert "sources.json" in _refused(vault, out)


def test_every_problem_is_named_at_once(vault: Path, out: Path) -> None:
    odd = {f"odd{n}" + "\n" * 9 + "x" * 5000: {} for n in range(50)}
    _files(out, briefing="x" * 8000, actions="\n".join([BIG] * 100), sources={**_without("slack"), **odd})
    message = _refused(vault, out)
    for text in (
        "7 things",
        "slack",
        "odd9",
        "github",
        "linear",
        "8,000",
        "Big one",
        "90 more",
        "102 posts",
        "[#INVOICE]",
    ):
        assert text in message, text
    assert len(message) < 3000


# --- the previous list ----------------------------------------------------------------------------------------


def _daily(vault: Path, ago: int, text: str) -> Path:
    path = vault / "action-items" / f"action-items-{_day(ago)}.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_latest_list_up_to_today_counts(vault: Path, out: Path) -> None:
    _daily(vault, 5, "- [ ] [#OLDER] **x**\n")
    _daily(vault, -1, "- [ ] [#TOMORROW] **x**\n")
    (vault / "action-items" / "action-items-notes.md").write_text("- [ ] [#NOTES] **x**\n", encoding="utf-8")
    _posts(vault, out)
    _daily(vault, 0, "- [ ] [#TODAY] **x**\n  - [ ] [#PART] **y**\n- [x] [#DONE] **z**\n")
    message = _refused(vault, out)
    assert "[#TODAY], [#PART]" in message and "INVOICE" not in message and "DONE" not in message
    _files(out, actions="- [X] [#TODAY] **x**\n  - [ ] [#PART] **y**\n")
    _posts(vault, out)
    shutil.rmtree(vault / "action-items")
    _files(out, actions="- [ ] **A new list**\n")
    _posts(vault, out)


def test_today_is_the_owners_day(vault: Path, tmp_path: Path) -> None:
    """These two zones are never on the same day."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    ahead = datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    (vault / "action-items" / f"action-items-{ahead}.md").write_text("- [ ] [#AHEAD] **x**\n", encoding="utf-8")
    old = "Europe/Prague"
    for zone, needed in (("Pacific/Kiritimati", True), ("Pacific/Pago_Pago", False)):
        _config(f"timezone: {old}", f"timezone: {zone}")(vault)
        old, folder = zone, tmp_path / zone
        prepared._all(vault, folder)
        _files(folder)
        assert ("[#AHEAD]" in _refused(vault, folder)) if needed else _posts(vault, folder)


UNREADABLE_LISTS: dict[str, Callable[[Path], object]] = {
    "not UTF-8": lambda path: path.write_bytes(b"caf\xe9"),
    "a folder": lambda path: path.mkdir(),
    "a link": lambda path: path.symlink_to(path.with_name("nowhere.md")),
}


@pytest.mark.parametrize("name", UNREADABLE_LISTS)
def test_a_previous_list_that_cannot_be_read_is_an_error(vault: Path, out: Path, name: str) -> None:
    UNREADABLE_LISTS[name](vault / "action-items" / f"action-items-{_day(0)}.md")
    message = _refused(vault, out)
    assert f"action-items-{_day(0)}.md" in message and "can't be read" in message
    assert "post this message here and stop" in message


def test_a_folder_of_lists_that_cannot_be_read_is_an_error(vault: Path, out: Path) -> None:
    shutil.rmtree(vault / "action-items")
    (vault / "action-items").write_text("x", encoding="utf-8")
    assert "can't be read" in _refused(vault, out)


# An open item of the previous list, and whether actions.md may leave it out. "Renew the passport" is muted (its
# note is personal/task-passport.md), "Plan the launch" is not (projects/web/task-launch.md).
MUTED = {
    "a link in its line": ("**Passport** · → [[personal/task-passport]]", True),
    "a link below it": ("**Passport**\n  - Refs: [[task-passport|the task]] · [[people/sam]] · [[web]]", True),
    "the whole path": ("**Passport** [[knowledge-base/personal/task-passport.md#Steps]]", True),
    "its name as the title": ("**renew  the Passport** — in spring", True),
    "a name in the text": ("**Passport** — renew the passport", False),
    "another task too": ("**Passport** [[task-passport]] [[projects/web/task-launch]]", False),
    "another task below": ("**Renew the passport**\n  - Refs: [[task-launch]]", False),
    "a task nobody knows": ("**Passport** [[task-passport]] [[personal/task-gone]]", False),
    "a finished task": ("**Passport** [[task-passport]] [[task-done]]", False),
    "no task": ("**Call Sam** [[people/sam]]", False),
    "a link of the next item": ("**Call Sam**\n- [x] **Passport** [[task-passport]]", False),
    "a link of an item in it": ("**Call Sam**\n  - [ ] **Passport** [[task-passport]]", False),
    "after an item in it": ("**Passport** [[task-passport]]\n  - [ ] **Part**\n  - Refs: [[task-launch]]", False),
}


@pytest.mark.parametrize("name", MUTED)
def test_only_an_item_about_a_muted_task_may_be_left_out(vault: Path, out: Path, name: str) -> None:
    text, may_stay_out = MUTED[name]
    _daily(vault, 0, f"- [ ] [#INVOICE] **Pay**\n- [ ] [#ODD] {text}\n")
    if may_stay_out:
        assert "[#ODD]" in _finish(vault, out)["message"]
        _posts(vault, out)
    else:
        assert "[#ODD]" in _refused(vault, out)


# An open item with its tag further on, and one in the new list that keeps it or doesn't.
TAG_FURTHER_ON = {
    "after a sign": ("⬜ [#ODD] **Wait for Sam**", "[#ODD] **Wait for Sam**", True),
    "after a color": ("🔴 [#ODD] **Pay the tax**", "🔴 [#ODD] **Pay the tax**", True),
    "in the bold title": ("**[#ODD] Pay the tax** — soon", "**[#ODD] Another title**", True),
    "now further on": ("[#ODD] **Pay the tax**", "⬜ **[#ODD] Pay the tax**", True),
    "dropped after a sign": ("⬜ [#ODD] **Wait for Sam**", "**Wait for Sam**", False),
    "dropped after a color": ("🔴 [#ODD] **Pay the tax**", "**Pay the tax**", False),
    "dropped from the title": ("**[#ODD] Pay the tax**", "**Pay the tax**", False),
    "only mentioned now": ("🔴 [#ODD] **Pay the tax**", "🔴 **Ask Sam about [#ODD]**", False),
    "only the second tag now": ("🔴 [#ODD] **Pay the tax**", "[#OTHER] [#ODD] **Ask Sam**", False),
}


@pytest.mark.parametrize("name", TAG_FURTHER_ON)
def test_signs_may_stand_before_a_tag_and_words_may_not(vault: Path, out: Path, name: str) -> None:
    before, now, kept = TAG_FURTHER_ON[name]
    _daily(vault, 0, f"- [ ] {before}\n")
    _files(out, actions=f"- [ ] {now}\n")
    assert _posts(vault, out) if kept else "[#ODD]" in _refused(vault, out)


# An open item without a tag, the new list, and the title that the last post names (None: nothing).
UNTAGGED = {
    "kept": ("**No tag here** — soon", "- [ ] **No tag here** — still open", None),
    "finished": ("**No tag here**", "- [x] **No tag here** — sent today", None),
    "kept with a tag": ("**No tag here**", "- [ ] [#NEW] **No tag here**", None),
    "kept without markup": (
        "🔴 **No _tag_  here:** see [the `list`](https://example.com)",
        "- [ ] no tag here: see the list",
        None,
    ),
    "kept from plain words": (
        "Ask [[people/sam|Sam]] about the lease — today",
        "- [ ] **Ask Sam about the lease**",
        None,
    ),
    "a tag mentioned": ("**Ask about [#ODD]**", "- [ ] **Ask about [#ODD]**", None),
    "a part of another item": ("[#ODD] **Big**\n  - [ ] **Its part**", "- [ ] [#ODD] **Big**", None),
    "a line in a comment": ("[#ODD] **Big**\n<!--\n- [ ] **Gone**\n-->", "- [ ] [#ODD] **Big**", None),
    "dropped": ("**No tag here** — soon", "- [ ] **Another**", "“No tag here”"),
    "reworded": ("**No tag here**", "- [ ] **Still no tag here**", "“No tag here”"),
    "only in a text": ("**No tag here**", "- [ ] **Another** — no tag here", "“No tag here”"),
    "only a heading": ("**No tag here**", "## No tag here\n- [ ] **Another**", "“No tag here”"),
    "plain words": ("⬜ Call `Sam` [#555] · by noon", "- [ ] **Another**", "“⬜ Call Sam #555”"),
    "a label first": ("**Urgent:** Call Sam — by noon", "- [ ] **Urgent:** Pay", "“Urgent: Call Sam”"),
    "one of two": ("**Call**\n- [ ] **Call**", "- [ ] **Call**", "“Call” (2 items there, 1 here)"),
    "the title of a tagged one": ("**Call**\n- [ ] [#ODD] **Call**", "- [ ] [#ODD] **Call**", "“Call”"),
    "under a finished one": (
        "[#ODD] **Big**\n- [x] **Done**\n  - [ ] **Its part**",
        "- [ ] [#ODD] **Big**",
        "“Its part”",
    ),
    "a comment never closed": ("**Ask <!-- Sam**", "- [ ] **Another**", "“Ask !-- Sam”"),
    "a long one": (f"**{'x' * 100}**", "- [ ] **Another**", f"“{'x' * 60}…”"),
    "another muted task": ("**Renew the passport** [[task-launch]]", "- [ ] **Another**", "“Renew the passport”"),
}


@pytest.mark.parametrize("name", UNTAGGED)
def test_an_item_without_a_tag_is_looked_for_by_its_title(vault: Path, out: Path, name: str) -> None:
    before, now, named = UNTAGGED[name]
    _daily(vault, 0, f"- [ ] {before}\n")
    _files(out, actions=now + "\n")
    message, last = _finish(vault, out)["message"], _posts(vault, out)[-1]
    assert last.splitlines()[-1].startswith("Notes: ")
    if named is None:
        assert "same title" not in message + last
    else:
        line = f"Open in the list of {_day(0)}, but not in this one under the same title: {named}."
        assert line in message and f"\n\n{line}\n\nNotes: " in last


def test_a_muted_item_without_a_tag_may_be_left_out(vault: Path, out: Path) -> None:
    _daily(vault, 0, "- [ ] **Renew the passport**\n- [ ] 🟢 **Passport photo** [[task-passport]]\n")
    _files(out, actions="- [ ] **Another**\n")
    assert "is muted: “Renew the passport”, “Passport photo”." in _finish(vault, out)["message"]
    assert "same title" not in _posts(vault, out)[-1]


def test_many_lost_titles_still_fit_in_a_post(vault: Path, out: Path) -> None:
    _daily(vault, 0, "".join(f"- [ ] **Item {n} {'x' * 100}**\n" for n in range(30)))
    for spare in (0, 200, 900):
        [item] = _items(1, LIMIT - spare)
        _files(out, actions=item)
        posts = _posts(vault, out)
        assert "Item 9 x" in posts[-1] and "Item 10 " not in posts[-1] and "and 20 more." in posts[-1]
        assert len(posts) == (2 if spare == 900 else 3)


def test_a_refusal_names_a_lost_title_too(vault: Path, out: Path) -> None:
    _daily(vault, 0, "- [ ] [#ODD] **Pay**\n- [ ] **No tag here**\n")
    _files(out, actions="- [ ] **Another**\n")
    message = _refused(vault, out)
    assert "[#ODD]" in message and "“No tag here”" in message and "last post" not in message


def _context(change: Callable[[dict[str, Any]], object]) -> Callable[[Path], object]:
    """session-context.json as prepare would have written it with other content."""

    def write(out: Path) -> None:
        from scout.hosted import output

        context = _json(out / "session-context.json")
        change(context)
        output.write(out, "context", {"session-context.json": json.dumps(context)})

    return write


NOTHING_MUTED: dict[str, Callable[[Path], object]] = {
    "gone": lambda out: (out / "session-context.json").unlink(),
    "changed by the agent": lambda out: (out / "session-context.json").write_text("{}", encoding="utf-8"),
    "no triggers": _context(lambda c: c.update(surface_triggers=None)),
    "muted is null": _context(lambda c: c["surface_triggers"].update(muted=None)),
    "muted is text": _context(lambda c: c["surface_triggers"].update(muted="knowledge-base/personal/task-passport.md")),
    "muted has numbers": _context(lambda c: c["surface_triggers"].update(muted=[5])),
    "no tasks": _context(lambda c: c.update(personal_tasks=None)),
}


@pytest.mark.parametrize("name", NOTHING_MUTED)
def test_in_doubt_nothing_is_muted(vault: Path, out: Path, name: str) -> None:
    _daily(vault, 0, "- [ ] [#ODD] **Passport** [[task-passport]]\n")
    NOTHING_MUTED[name](out)
    message = _refused(vault, out)
    assert "[#ODD]" in message and "session-context.json" in message
    _files(out, actions="- [ ] [#ODD] **Passport**\n")
    assert "session-context.json" in _finish(vault, out)["message"]


def test_the_text_and_the_command_look_for_the_same_tags() -> None:
    from scout.hosted import finish

    text = (PLUGIN_ROOT / "phases/agnes/briefing.md").read_text(encoding="utf-8")
    patterns = re.findall(r're\.(?:findall|sub)\(r"(.+?)", (?:before|now|r"\\1")', text)
    ours = (finish.COMMENT, finish.OPEN_TAG, finish.KEPT_TAG, finish.UNTAGGED)
    assert patterns == [pattern.pattern for pattern in ours]


COMMENTS = {
    "in one": ("<!-- deleted:\n- [ ] [#ODD] **x**\n-->\n", False),
    "in one that starts after text": ("- [ ] [#INVOICE] **x** <!--\n- [ ] [#ODD] **x**\n-->\n", False),
    "after one": ("<!--\nx\n-->\n- [ ] [#ODD] **x**\n", True),
    "after one that is never closed": ("<!-- x\n- [ ] [#ODD] **x**\n", True),
    "before one": ("- [ ] [#ODD] **x** <!--\nx\n-->\n", True),
    "after a quoted one": ("- [x] **Explain `<!--` to Sam**\n- [ ] [#ODD] **x**\n\n<!-- a note -->\n", True),
    "after one quoted twice": ("- [x] **Explain ``<!--`` to Sam**\n- [ ] [#ODD] **x**\n\n<!-- a note -->\n", True),
    "in one after a lone backtick": ("- [x] **A ` in it**\n<!--\n- [ ] [#ODD] **x**\n-->\n", False),
    "in one that has a backtick": ("<!-- `a` and `\n- [ ] [#ODD] **x**\n-->\n", False),
}


@pytest.mark.parametrize("name", COMMENTS)
def test_a_row_in_a_comment_is_not_an_item(vault: Path, out: Path, name: str) -> None:
    text, needed = COMMENTS[name]
    _daily(vault, 0, text)
    assert ("[#ODD]" in _refused(vault, out)) if needed else _posts(vault, out)


def test_a_comment_in_the_new_list_is_an_error(vault: Path, out: Path) -> None:
    _files(out, actions="- [ ] **Explain `<!--` to Sam**\n\n<!--\n- [ ] [#INVOICE] **Pay**\n-->\n")
    message = _refused(vault, out)
    assert "line 3:" in message and "[#INVOICE]" in message, "a row nobody sees is a dropped one"


def test_a_quoted_comment_hides_nothing_in_the_new_list(vault: Path, out: Path) -> None:
    items = "- [ ] [#HTML] **Explain `<!--` to Sam**\n- [ ] [#PAY] **Pay**\n- [ ] [#TAX] **Tax**\n"
    _daily(vault, 0, f"{items}\n<!-- a note -->\n")
    _files(out, actions=f"{items}- [ ] **Draw an arrow --> for Priya**\n")
    _posts(vault, out)
    _files(out, actions=items.splitlines()[0])
    assert "[#PAY], [#TAX]" in _refused(vault, out)


def test_a_tag_has_to_be_there_as_often_as_before(vault: Path, out: Path) -> None:
    twice = "- [ ] [#ODD] **x**\n- [ ] [#ODD] **Renew the passport**\n"
    _daily(vault, 0, twice)
    _files(out, actions="- [ ] [#ODD] **x**\n")
    assert "[#ODD] (2 items there, 1 here)" in _refused(vault, out)
    _files(out, actions=twice.replace("[ ]", "[x]", 1))
    _posts(vault, out)
    _daily(vault, 0, twice.replace("**x**", "**Passport** [[task-passport]]"))
    _files(out, actions="- [ ] **Another**\n")
    assert "muted: [#ODD]." in _finish(vault, out)["message"]


# --- the run and the folder -----------------------------------------------------------------------------------


def test_a_call_that_is_not_right_is_refused(vault: Path, out: Path, tmp_path: Path) -> None:
    _posts(vault, out)
    assert "--trial" in _refused(vault, out, trial=False)
    _posts(vault, out)
    assert "SCOUT_DATA_DIR" in _refused("", out)
    assert "SCOUT_DATA_DIR" in _refused(tmp_path / "no notes", out)
    assert "--out" in _refused(vault, "")
    assert "--out" in _refused(vault, vault / KB)
    assert "prepare" in _refused(vault, tmp_path / "nothing here")
    assert _git(vault, "status", "--porcelain") == ""


@pytest.mark.parametrize("change", ["gone", "changed", "a link"])
def test_run_json_has_to_be_prepares_own(vault: Path, out: Path, tmp_path: Path, change: str) -> None:
    """Else the agent could take a source it did not read off the list."""
    path = out / "run.json"
    text = path.read_text(encoding="utf-8")
    path.unlink()
    if change == "changed":
        path.write_text(text.replace('"github",', ""), encoding="utf-8")
    elif change == "a link":
        (tmp_path / "elsewhere.json").write_text(text, encoding="utf-8")
        path.symlink_to(tmp_path / "elsewhere.json")
    message = _refused(vault, out)
    assert "run.json" in message and "prepare" in message
    path.unlink(missing_ok=True)
    for step in prepared.STEPS:
        _prepare(step, vault, out)
    _posts(vault, out)


def test_a_correction_replaces_the_posts(vault: Path, out: Path) -> None:
    _files(out, actions=ACTIONS + "\n".join(_items(4, 7000)))
    assert len(_posts(vault, out)) == 5
    _files(out)
    assert len(_posts(vault, out)) == 2
    _files(out, briefing="nothing")
    _refused(vault, out)


def test_a_write_that_fails_halfway_leaves_no_posts(vault: Path, out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write = safe_write.atomic_write_text

    def full_disk(path: Path, text: str) -> None:
        if path.name == "02.md":
            raise OSError("no space left")
        write(path, text)

    monkeypatch.setattr(safe_write, "atomic_write_text", full_disk)
    message = _refused(vault, out)
    assert "full disk" in message and "post this message here, post nothing from posts/, and stop" in message
    assert "another folder" not in message, "there is no run.json in another folder"
    monkeypatch.undo()
    _posts(vault, out)


def test_posts_that_cannot_be_removed_are_not_to_be_posted(vault: Path, out: Path) -> None:
    _posts(vault, out)
    (out / "posts").chmod(0o500)
    try:
        answer = _finish(vault, out)
    finally:
        (out / "posts").chmod(0o700)
    assert not answer["ok"] and "post nothing from posts/" in answer["message"]


def test_a_stopped_write_costs_no_try(vault: Path, out: Path) -> None:
    _posts(vault, out)
    left = out / "posts/.02.md.0123456789ab.tmp"
    left.write_text("half a po", encoding="utf-8")
    (out / "posts/02.md").unlink()
    assert len(_posts(vault, out)) == 2 and not left.exists()


NOT_OURS: dict[str, Callable[[Path], object]] = {
    "posts/03.md": lambda out: (out / "posts/03.md").write_text("mine"),
    "posts/01.md": lambda out: (out / "posts/01.md").write_text("changed since"),
    "posts/note.txt": lambda out: (out / "posts/note.txt").write_text("mine"),
    "posts/.09.md.0123456789ab.tmp": lambda out: (out / "posts/.09.md.0123456789ab.tmp").write_text("no such post"),
    "posts/.02.md.0123456789ab.tmp": lambda out: (out / "posts/.02.md.0123456789ab.tmp").symlink_to(out / "run.json"),
    "posts/more": lambda out: (out / "posts/more").mkdir(),
    "posts/link.md": lambda out: (out / "posts/link.md").symlink_to(out / "run.json"),
    ".finish.json": lambda out: (out / ".finish.json").write_text("{}"),
}


@pytest.mark.parametrize("name", NOT_OURS)
def test_only_its_own_posts_are_removed(vault: Path, out: Path, name: str) -> None:
    _posts(vault, out)
    if name == ".finish.json":
        shutil.rmtree(out / "posts")
    NOT_OURS[name](out)
    there = _contents(out)
    answer = _finish(vault, out)
    assert not answer["ok"] and name in answer["message"]
    ours = {"posts/01.md", "posts/02.md", ".finish.json"} - {name}
    assert _contents(out) == {k: v for k, v in there.items() if k not in ours}


@pytest.mark.parametrize("record", ["kept", "forged"])
def test_a_linked_posts_folder_is_never_followed(vault: Path, out: Path, tmp_path: Path, record: str) -> None:
    _posts(vault, out)
    elsewhere = tmp_path / "elsewhere"
    (out / "posts").rename(elsewhere)
    (out / "posts").symlink_to(elsewhere, target_is_directory=True)
    if record == "forged":
        saved = _json(out / ".finish.json")
        saved["files"] = {"../elsewhere/01.md": saved["files"]["posts/01.md"], **saved["files"]}
        (out / ".finish.json").write_text(json.dumps(saved), encoding="utf-8")
        (out / "posts").unlink()
        _posts(vault, out)
    else:
        assert "posts" in _finish(vault, out)["message"]
    assert sorted(p.name for p in elsewhere.iterdir()) == ["01.md", "02.md"]


def test_an_unexpected_error_is_one_sentence_without_the_errors_text(
    vault: Path, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("a private line of a note")

    _posts(vault, out)
    monkeypatch.setattr("scout.hosted.finish.split", broken)
    message = _finish(vault, out)["message"]
    assert "RuntimeError" in message and "private line" not in message
    assert "post this message here and stop" in message
    assert not list((out / "posts").iterdir())
