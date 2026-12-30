from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest

from scout.action_items import retitle
from scout.first_run import claude
from scout.first_run.claude import Briefing, ClaudeUnavailable
from scout.first_run.model import Item
from scout.first_run.redact import redact

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _item(n: int, days: float = 1.0, project: str = "example-org/app", kind: str = "todo", text: str = "") -> Item:
    return Item(
        project=project,
        kind=kind,  # type: ignore[arg-type]
        text=text or f"task number {n}",
        ref=f"ref-{n}",
        at=NOW - timedelta(days=days),
        path=f"/x/{n}",
        id=f"n{n}",
    )


def _reply(**kw: object) -> str:
    return json.dumps(kw)


def test_payload_is_redacted_and_capped() -> None:
    items = [_item(i, text="x" * 500) for i in range(100)]
    items[0] = _item(0, text="[REDACTED] token")
    out = claude.payload(items, NOW)
    assert len(out) == 80
    assert all(len(p["text"]) <= 200 for p in out)
    assert set(out[0]) == {"id", "project", "kind", "text", "age"}
    assert "ghp_" not in json.dumps(out)
    assert claude.payload([_item(1, days=3)], NOW)[0]["age"] == "3d"
    assert claude.payload([_item(1, days=0.1)], NOW)[0]["age"] == "2h"


def test_parse_reply_validates() -> None:
    known = {f"n{i}" for i in range(1, 12)}
    focus = [{"title": f"Do {i}", "body": "b", "ids": [f"n{i}"]} for i in range(1, 8)]
    text = (
        "Here you go:\n"
        + _reply(
            focus=focus + [{"title": "Ghost", "body": "b", "ids": ["zz9"]}],
            todo=[{"title": "Mixed", "body": "b", "ids": ["zz9", "n9"]}],
            watching=[],
            summaries={"example-org/app": "Two sentences.", "other/unknown": "dropped"},
        )
        + "\nThanks!"
    )
    b = claude.parse_reply(text, known, projects={"example-org/app"})
    assert len(b.focus) == 5
    assert all(e.item_ids and set(e.item_ids) <= known for e in b.focus)
    assert b.todo[0].item_ids == ("n9",)
    assert b.summaries == {"example-org/app": "Two sentences."}
    assert b.by == "claude"
    with pytest.raises(ValueError):
        claude.parse_reply("I could not help with that.", known)


def test_parse_reply_clamps_text() -> None:
    long = {"title": "t" * 200, "body": "b" * 500, "ids": ["n1"]}
    b = claude.parse_reply(_reply(focus=[long], todo=[], watching=[]), {"n1"})
    assert len(b.focus[0].title) <= 80 and len(b.focus[0].body) <= 200


def test_parse_reply_recency_gate() -> None:
    known = {"n1", "n2", "n3"}
    reply = _reply(
        focus=[{"title": "Old", "body": "b", "ids": ["n1"]}],
        todo=[{"title": "New", "body": "b", "ids": ["n1", "n2"]}],
        watching=[{"title": "Old watch", "body": "b", "ids": ["n3"]}],
    )
    b = claude.parse_reply(reply, known, recent_ids={"n2"})
    assert b.focus == []
    assert b.todo[0].item_ids == ("n1", "n2")
    assert b.watching[0].item_ids == ("n3",)  # watching is not a daily-file section


def test_local_briefing_caps_and_recency() -> None:
    fresh = [_item(i, days=0.5) for i in range(1, 30)]
    old = [_item(100 + i, days=20, kind="session_open") for i in range(10)]
    b = claude.local_briefing(fresh + old, NOW)
    assert b.by == "local"
    assert len(b.focus) <= 5 and len(b.todo) <= 10 and len(b.watching) <= 3
    old_ids = {i.id for i in old}
    assert not [e for e in b.focus + b.todo if set(e.item_ids) & old_ids]
    assert b.focus and all(len(e.title) <= 80 and len(e.body) <= 200 for e in b.focus)
    assert set(b.summaries) <= {i.project for i in fresh + old}


def test_local_briefing_empty() -> None:
    b = claude.local_briefing([], NOW)
    assert (b.focus, b.todo, b.watching, b.summaries) == ([], [], [], {})


def _result(text: str, **kw: object) -> list[dict[str, object]]:
    return [
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "result", "result": text, **kw},
    ]


def _raise(exc: BaseException):  # type: ignore[no-untyped-def]
    def runner(*a, **k):  # type: ignore[no-untyped-def]
        raise exc

    return runner


@pytest.mark.parametrize(
    "runner",
    [
        _raise(FileNotFoundError("claude")),
        _raise(retitle.PaidKeyRefused("would bill")),
        _raise(TimeoutError()),
        lambda *a, **k: (1, _result("x"), ["boom"]),
        lambda *a, **k: (0, _result("oops", is_error=True), []),
        lambda *a, **k: (0, _result("just prose, no json"), []),
        lambda *a, **k: (0, [{"type": "system", "subtype": "init", "apiKeySource": "none"}], []),
        lambda *a, **k: (0, [], []),
    ],
)
def test_claude_failures_fall_back(runner) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ClaudeUnavailable) as e:
        claude.ask([_item(1)], NOW, runner=runner)
    assert str(e.value).strip()


def test_ask_uses_login_only_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    seen: dict[str, object] = {}

    def spy(argv, text, *, env, cwd, timeout_s):  # type: ignore[no-untyped-def]
        seen.update(argv=argv, text=text, env=env, cwd=cwd, timeout_s=timeout_s)
        reply = _reply(focus=[{"title": "Ship it", "body": "b", "ids": ["n1"]}], todo=[], watching=[])
        return 0, _result(reply), []

    b = claude.ask([_item(1)], NOW, runner=spy)
    argv = seen["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--max-budget-usd") + 1] == "0.50"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--tools") + 1] == ""
    assert "ANTHROPIC_API_KEY" not in seen["env"]  # type: ignore[operator]
    assert seen["timeout_s"] == 120
    assert '"n1"' in str(seen["text"]) and claude.PROMPT in str(seen["text"])
    assert isinstance(b, Briefing) and b.by == "claude" and b.focus[0].item_ids == ("n1",)


def test_an_error_result_is_a_failure_even_with_exit_0_and_a_usable_reply() -> None:
    item = _item(1)
    reply = json.dumps({"focus": [{"title": "Do it", "body": "", "ids": [item.id]}]})
    assert claude.ask([item], NOW, runner=lambda *a, **k: (0, _result(reply), [])).focus
    with pytest.raises(ClaudeUnavailable):
        claude.ask([item], NOW, runner=lambda *a, **k: (0, _result(reply, is_error=True), []))


def test_a_silent_claude_is_stopped_at_the_given_timeout(tmp_path) -> None:  # type: ignore[no-untyped-def]
    code, events, _ = retitle._stream_claude(["/bin/sleep", "60"], "", env={}, cwd=str(tmp_path), timeout_s=0.2)
    assert code < 0 and events == []  # stopped by a signal: left alone it would have ended with 0


def test_retitle_defaults_unchanged() -> None:
    assert retitle.model_argv("sonnet")[-1] == retitle.MAX_BUDGET_USD
    assert retitle.model_argv("sonnet", max_budget_usd="0.50")[-1] == "0.50"


def test_sanitize_hostile_title() -> None:
    hostile = "- [ ] # [[Evil]] [x](https://e) <b>bold</b> `code` a|b"
    out = claude._sanitize(hostile)
    for bad in ("[[", "]]", "](", "<", ">", "`", "|"):
        assert bad not in out
    assert not out.startswith(("-", "#", "*", ">", "["))
    assert "Evil" in out
    assert claude._sanitize("1. > ## --- Do the thing.") == "Do the thing."
    b = claude.parse_reply(
        _reply(focus=[{"title": hostile, "body": "- [[Link]] ok", "ids": ["n1"]}], summaries={"p": "# [[X]] fine"}),
        {"n1"},
        projects={"p"},
    )
    assert "[[" not in b.focus[0].title + b.focus[0].body and b.focus[0].body == "Link ok"
    assert b.summaries == {"p": "X fine"}


def test_prompt_guards_untrusted_text() -> None:
    assert claude.GUARD in claude.PROMPT
    assert "<<<ITEMS" in claude.PROMPT and "ITEMS>>>" in claude.PROMPT_END


def test_ids_are_cited_once() -> None:
    reply = _reply(
        focus=[{"title": "A", "body": "", "ids": ["n1"]}],
        todo=[{"title": "B", "body": "", "ids": ["n1"]}, {"title": "C", "body": "", "ids": ["n1", "n2"]}],
        watching=[{"title": "D", "body": "", "ids": ["n2"]}],
    )
    b = claude.parse_reply(reply, {"n1", "n2"})
    assert [e.item_ids for e in b.focus] == [("n1",)]
    assert [e.item_ids for e in b.todo] == [("n2",)]
    assert b.watching == []


def test_payload_carries_redaction_mask(tmp_path) -> None:  # type: ignore[no-untyped-def]
    text = redact("deploy with ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8", home=tmp_path)
    out = claude.payload([_item(1, text=text)], NOW)
    assert "ghp_" not in json.dumps(out)
    assert "[redacted]" in out[0]["text"]


def test_parse_reply_fenced_and_braces() -> None:
    body = _reply(focus=[{"title": "A", "body": "", "ids": ["n1"]}], todo=[], watching=[])
    fenced = "```json\n" + body + "\n```"
    assert claude.parse_reply(fenced, {"n1"}).focus[0].item_ids == ("n1",)
    with pytest.raises(ValueError):
        claude.parse_reply("Use {curly} braces, then {more} of them.", {"n1"})


CONTROL = r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]"


def test_claudes_reply_loses_control_and_bidi_characters() -> None:
    nasty = "Ship \x1b]0;pwned\x07it\x1b[31m now\u202e \u2067x\u2069"
    reply = _reply(
        focus=[{"title": nasty, "body": nasty, "ids": ["n1"]}], todo=[], watching=[], summaries={"app": nasty}
    )
    b = claude.parse_reply(reply, {"n1"}, projects={"app"})
    for text in (b.focus[0].title, b.focus[0].body, b.summaries["app"]):
        assert not re.search(CONTROL, text), repr(text)
        assert "Ship" in text and "now" in text
    assert not re.search(CONTROL, claude._sanitize(nasty))


@pytest.mark.parametrize("code", [-15, -9, 143, 1])
@pytest.mark.parametrize("events", [[], _result("x"), _result("x", is_error=True)], ids=["no-init", "reply", "error"])
def test_a_timeout_is_told_by_the_clock(monkeypatch: pytest.MonkeyPatch, code: int, events: list) -> None:
    ticks = iter([0.0, 121.0])
    monkeypatch.setattr(claude, "_clock", lambda: next(ticks))
    with pytest.raises(ClaudeUnavailable, match=r"^Claude took longer than 120 s$"):
        claude.ask([_item(1)], NOW, runner=lambda *a, **k: (code, events, []))


def test_a_plain_not_logged_in_is_named() -> None:
    with pytest.raises(ClaudeUnavailable, match="isn't signed in"):
        claude.ask([_item(1)], NOW, runner=lambda *a, **k: (1, [], ["Not logged in"]))


def test_an_early_signal_is_not_called_a_timeout() -> None:
    with pytest.raises(ClaudeUnavailable, match=r"^claude was stopped by signal 9$"):
        claude.ask([_item(1)], NOW, runner=lambda *a, **k: (-9, [], []))


@pytest.mark.parametrize(
    ("said", "reason"),
    [
        ("Invalid API key · Please run /login", "isn't signed in"),
        ("Not logged in", "isn't signed in"),
        ("Usage limit reached, resets at 5pm", "claude reported an error: Usage limit reached, resets at 5pm"),
    ],
)
def test_the_reason_is_claudes_own_even_when_it_exits_1(said: str, reason: str) -> None:
    with pytest.raises(ClaudeUnavailable, match=reason):
        claude.ask([_item(1)], NOW, runner=lambda *a, **k: (1, _result(said, is_error=True), []))


@pytest.mark.parametrize(
    "runner",
    [
        _raise(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")),
        lambda *a, **k: (0, _result('{"focus": ' + "[" * 200_000), []),
        lambda *a, **k: (0, _result('{"focus": ' + "[" * 200_000 + "]" * 200_000 + "}"), []),
        lambda *a, **k: (0, _result('{"focus": [], "todo": [], "watching": []}'), []),
        lambda *a, **k: (0, _result('{"focus": [{"title": "Fix it", "ids": ["N1"]}]}'), []),
    ],
    ids=["not-utf8", "deep-open", "deep-closed", "all-empty", "only-unknown-ids"],
)
def test_unusable_output_falls_back(runner) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(ClaudeUnavailable):
        claude.ask([_item(1)], NOW, runner=runner)


def test_ask_sends_exactly_prompt_text() -> None:
    seen: list[str] = []

    def runner(argv: list[str], stdin: str, **_: object) -> tuple[int, list[dict[str, object]], list[str]]:
        seen.append(stdin)
        return 0, _result(_reply(focus=[{"title": "Fix it", "ids": ["n1"]}])), []

    items = [_item(1), _item(2)]
    claude.ask(items, NOW, runner=runner)
    assert seen == [claude.prompt_text(claude.payload(items, NOW))]
