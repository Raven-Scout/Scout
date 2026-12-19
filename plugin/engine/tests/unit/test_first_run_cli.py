"""``scoutctl try``: the command end to end, on a fake home. No real home, no real ``claude``."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.first_run import claude as claude_mod
from scout.first_run import run as run_mod
from scout.first_run.claude import Briefing, ClaudeUnavailable, Entry
from scout.first_run.model import Item
from scout.first_run.run import DRY_RUN_MARKER

runner = CliRunner()

CWD = "/Users/alex/code/example-repo"
INSTALLER = "curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash"
PKG = Path(__file__).resolve().parents[2] / "scout" / "first_run"
BANNED = ("scout.scripts.bootstrap", "scout.scripts.phase_assembly", "scout.engine_checkout")


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Alex",
        "GIT_AUTHOR_EMAIL": "alex@example.com",
        "GIT_COMMITTER_NAME": "Alex",
        "GIT_COMMITTER_EMAIL": "alex@example.com",
    }
    subprocess.run(["git", "-C", str(repo), *args], env=env, capture_output=True, text=True, check=True)


def _fake_home(home: Path) -> None:
    """One transcript, one repo with a fresh TODO, one note."""
    stamp = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    proj = home / ".claude" / "projects" / "-Users-alex-code-example-repo"
    proj.mkdir(parents=True)
    rows = [
        {
            "type": "user",
            "cwd": CWD,
            "timestamp": stamp,
            "message": {"role": "user", "content": "finish the uvx install path"},
        },
        {
            "type": "assistant",
            "cwd": CWD,
            "timestamp": stamp,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Want me to start with the docs?"}]},
        },
    ]
    (proj / "11111111-1111-1111-1111-111111111111.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    repo = home / "code" / "app"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "alex@example.com")
    (repo / "cli.py").write_text("# TODO: drop the legacy flag\n")
    _git(repo, "add", "cli.py")
    _git(repo, "commit", "-q", "-m", "change")
    notes = home / "notes"
    notes.mkdir()
    (notes / "today.md").write_text("# Today\n- [ ] book the dentist\n")


def _briefing(items: list[Item]) -> Briefing:
    return Briefing(
        focus=[Entry("Finish the install path", "It is half done.", (items[0].id,))],
        todo=[],
        watching=[],
        summaries={},
        by="claude",
    )


@pytest.fixture
def fake_ask(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def _ask(items: list[Item], now: datetime, **_: object) -> Briefing:
        calls.append(len(items))
        return _briefing(items)

    monkeypatch.setattr(claude_mod, "ask", _ask)
    return calls


def _invoke(*args: str, vault: Path | None = None) -> Any:
    target = vault or Path.home() / "Scout"
    return runner.invoke(cli.app, ["try", "--vault", str(target), *args])


def test_try_end_to_end_writes_vault(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke()
    assert result.exit_code == 0, result.output
    vault = Path.home() / "Scout"
    assert list((vault / "action-items").glob("action-items-*.md"))
    assert list((vault / "knowledge-base" / "projects").glob("*/*.md"))
    out = result.stdout
    assert "Claude Code sessions" in out and "Git repos" in out and "Notes" in out
    assert "scoutctl setup" in out and INSTALLER in out
    assert len(fake_ask) == 1 and fake_ask[0] > 0
    assert "Finish the install path" in out and "written by Claude" in out
    assert "~/" in out.split("Your briefing", 1)[1]


def test_try_local_only_never_calls_claude(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke("--local-only")
    assert result.exit_code == 0, result.output
    assert fake_ask == []
    assert (Path.home() / "Scout" / ".scout-try.json").exists()


def test_try_claude_unavailable_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(items: list[Item], now: datetime, **_: object) -> Briefing:
        raise ClaudeUnavailable("the claude CLI isn't installed")

    monkeypatch.setattr(claude_mod, "ask", _boom)
    _fake_home(Path.home())
    result = _invoke()
    assert result.exit_code == 0, result.output
    assert "Claude step skipped: the claude CLI isn't installed. Writing the local briefing." in result.stdout
    assert list((Path.home() / "Scout" / "action-items").glob("action-items-*.md"))


def test_try_dry_run_prints_payload_writes_nothing(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke("--dry-run")
    assert result.exit_code == 0, result.output
    assert DRY_RUN_MARKER in result.stdout
    sent = result.stdout.split(DRY_RUN_MARKER + "\n", 1)[1]
    assert sent.startswith(claude_mod.PROMPT) and sent.endswith(claude_mod.PROMPT_END)
    payload = json.loads(sent[len(claude_mod.PROMPT) : -len(claude_mod.PROMPT_END)])
    assert payload and {"id", "project", "kind", "text", "age"} <= set(payload[0])
    assert fake_ask == []
    assert not (Path.home() / "Scout").exists()


def _fixed_items() -> list[Item]:
    at = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    return [
        Item("example-org/app", "session_ask", "finish the uvx install path", 'session "finish"', at, "~/x", 3, "s1"),
        Item("example-org/app", "todo", "drop the legacy flag", "~/code/app/cli.py:3", at, "~/code/app", 1, "g1"),
        Item("notes", "checkbox", "book the dentist", "notes/today.md:2", at, "~/notes/today.md", 1, "n1"),
    ]


def _fake_mine(monkeypatch: pytest.MonkeyPatch, items: list[Item], counts: dict[str, int] | None = None) -> None:
    from scout.first_run.mine import MineResult
    from scout.first_run.model import SourceReport

    reports = [
        SourceReport("sessions", [i for i in items if i.kind.startswith("session")], {"sessions": 3, "projects": 1}),
        SourceReport("git", [i for i in items if i.kind == "todo"], {"repos": 1, "todos": 1, "branches": 1}),
        SourceReport("notes", [i for i in items if i.kind == "checkbox"], counts or {}),
    ]
    monkeypatch.setattr(run_mod, "mine", lambda ctx: MineResult(items=items, reports=reports, elapsed_s=0.1))


def _opts(**kw: Any) -> run_mod.TryOptions:
    home = Path.home()
    base: dict[str, Any] = {
        "vault": home / "Scout",
        "home": home,
        "claude_home": home / ".claude",
        "now": datetime(2026, 12, 18, 11, 0, tzinfo=UTC),
    }
    return run_mod.TryOptions(**{**base, **kw})


def test_dry_run_text_is_exactly_what_ask_sends(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    items = _fixed_items()
    _fake_mine(monkeypatch, items)
    out = io.StringIO()
    assert run_mod.run_try(_opts(dry_run=True), out) == 0
    shown = out.getvalue().split(DRY_RUN_MARKER + "\n", 1)[1]

    sent: list[str] = []

    def recorder(argv: list[str], stdin: str, **_: object) -> tuple[int, list[dict[str, object]], list[str]]:
        sent.append(stdin)
        return -15, [], []

    with pytest.raises(ClaudeUnavailable):
        claude_mod.ask(items, datetime(2026, 12, 18, 11, 0, tzinfo=UTC), runner=recorder)
    assert sent == [shown]

    out = io.StringIO()
    run_mod.run_try(_opts(dry_run=True, as_json=True), out)
    assert json.loads(out.getvalue())["prompt"] == shown


def test_dry_run_with_nothing_found_says_nothing_would_be_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    _fake_mine(monkeypatch, [])
    out = io.StringIO()
    run_mod.run_try(_opts(dry_run=True), out)
    assert run_mod.DRY_RUN_EMPTY in out.getvalue() and DRY_RUN_MARKER not in out.getvalue()


def test_source_lines_count_folders_and_files_and_say_one_item(monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    items = _fixed_items()
    _fake_mine(monkeypatch, items, {"roots": 659, "folders": 3, "files": 656, "items": 1})
    out = io.StringIO()
    run_mod.run_try(_opts(no_write=True, local_only=True), out)
    text = out.getvalue()
    assert "3 folders, 656 files · 1 open item (checkboxes, TODO lines)" in text
    assert "1 open branch\n" in text
    session_line = next(ln for ln in text.splitlines() if "finish the uvx install path" in ln and "▸" in ln)
    assert session_line.endswith('▸ "finish the uvx install path" (session, 2 h ago, asked 3×)')
    assert session_line.count("finish") == 1


def test_try_no_write_prints_only(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke("--no-write")
    assert result.exit_code == 0, result.output
    assert not (Path.home() / "Scout").exists()
    assert "--no-write: nothing was written." in result.stdout
    assert "Finish the install path" in result.stdout


def test_try_json_with_claude_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(items: list[Item], now: datetime, **_: object) -> Briefing:
        raise ClaudeUnavailable("claude isn't logged in.")

    monkeypatch.setattr(claude_mod, "ask", _boom)
    _fake_home(Path.home())
    result = _invoke("--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["briefing_by"] == "local"
    assert doc["claude_skipped"] == "claude isn't logged in."
    assert doc["briefing"]["focus"]
    assert str(Path.home()) not in result.stdout


def test_try_json_dry_run_is_one_document(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke("--json", "--dry-run")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["dry_run"] is True and doc["payload"]
    assert not (Path.home() / "Scout").exists()


def test_try_json_carries_briefing(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    doc = json.loads(_invoke("--json", "--no-write").stdout)
    assert doc["briefing"]["focus"][0]["title"] == "Finish the install path"
    assert doc["briefing"]["focus"][0]["refs"]


def test_try_preview_on_installed_still_asks_and_shows_briefing(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    vault = Path.home() / "Scout"
    vault.mkdir()
    (vault / "scout-config.yaml").write_text("user: {}\n")
    result = _invoke()
    assert len(fake_ask) == 1
    assert "Finish the install path" in result.stdout


def test_try_write_oserror_is_one_line(fake_ask: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    def _deny(*a: object, **k: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(run_mod, "write_vault", _deny)
    _fake_home(Path.home())
    result = _invoke()
    assert result.exit_code == 1
    assert "Couldn't write to ~/Scout: Permission denied" in result.stdout
    assert "Traceback" not in result.output


def test_try_ctrl_c_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    def _interrupt(items: list[Item], now: datetime, **_: object) -> Briefing:
        raise KeyboardInterrupt

    monkeypatch.setattr(claude_mod, "ask", _interrupt)
    _fake_home(Path.home())
    result = _invoke()
    assert result.exit_code == 130
    assert "Stopped." in result.output
    assert not (Path.home() / "Scout").exists()


def test_try_json_is_one_document(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    result = _invoke("--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.stdout)
    assert doc["schema_version"] == 1
    assert doc["briefing_by"] == "claude"
    assert doc["claude_skipped"] is None
    assert {s["name"] for s in doc["sources"]} == {"sessions", "git", "notes"}
    assert doc["top"] and doc["written"]


def test_try_on_installed_vault_is_preview(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    vault = Path.home() / "Scout"
    vault.mkdir()
    cfg = vault / "scout-config.yaml"
    cfg.write_text("user:\n  name: Alex\n")
    result = _invoke()
    assert result.exit_code == 0, result.output
    assert "preview" in result.stdout
    assert cfg.read_text() == "user:\n  name: Alex\n"
    assert sorted(p.name for p in vault.iterdir()) == ["scout-config.yaml"]


def test_try_default_vault_is_setups_scout_data_dir(fake_ask: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_home(Path.home())
    installed = Path.home() / "vaults" / "work"
    installed.mkdir(parents=True)
    cfg = installed / "scout-config.yaml"
    cfg.write_text("user:\n  name: Alex\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(installed))
    monkeypatch.chdir(Path.home())
    result = runner.invoke(cli.app, ["try"])
    assert result.exit_code == 0, result.output
    assert "preview" in result.stdout and "~/vaults/work" in result.stdout
    assert sorted(p.name for p in installed.iterdir()) == ["scout-config.yaml"]
    assert not (Path.home() / "Scout").exists()


def test_try_default_vault_without_scout_data_dir_is_home_scout(
    fake_ask: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_home(Path.home())
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    monkeypatch.chdir(Path.home())
    result = runner.invoke(cli.app, ["try", "--local-only"])
    assert result.exit_code == 0, result.output
    assert (Path.home() / "Scout" / ".scout-try.json").is_file()


def test_try_on_foreign_folder_asks_for_an_empty_one(fake_ask: list[int]) -> None:
    _fake_home(Path.home())
    vault = Path.home() / "Docs"
    vault.mkdir()
    (vault / "thesis.md").write_text("mine")
    result = _invoke(vault=vault)
    assert result.exit_code == 0, result.output
    assert "--vault" in result.stdout and "empty" in result.stdout
    assert sorted(p.name for p in vault.iterdir()) == ["thesis.md"]


def test_try_with_nothing_found(fake_ask: list[int]) -> None:
    result = _invoke()
    assert result.exit_code == 0, result.output
    assert fake_ask == []
    assert "~/.claude/projects" in result.stdout and "~/code" in result.stdout and "~/notes" in result.stdout
    daily = list((Path.home() / "Scout" / "action-items").glob("action-items-*.md"))
    assert len(daily) == 1
    assert "Run notes & connector availability" in daily[0].read_text()


def test_try_rejects_bad_days() -> None:
    assert _invoke("--days", "0").exit_code == 2
    assert _invoke("--days", "91").exit_code == 2


def _modules() -> list[Path]:
    return sorted(PKG.rglob("*.py"))


def test_first_run_never_touches_plugin_root() -> None:
    """(a) static: no banned import, no plugin-root name or string anywhere in scout/first_run."""
    assert _modules()
    for path in _modules():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                names = [base] + [f"{base}.{a.name}" for a in node.names]
            else:
                names = []
            for name in names:
                assert not name.startswith(BANNED), f"{path.name} imports {name}"
            if isinstance(node, ast.Name):
                assert node.id != "plugin_root", f"{path.name} uses plugin_root"
            if isinstance(node, ast.Attribute):
                assert node.attr != "plugin_root", f"{path.name} uses .plugin_root"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert "CLAUDE_PLUGIN_ROOT" not in node.value and "plugin_root" not in node.value, path.name


def test_first_run_imports_never_load_plugin_root_modules() -> None:
    """(b) dynamic: a fresh interpreter importing the command's modules loads none of the banned ones."""
    code = (
        "import sys, json;"
        "import scout.first_run.run, scout.first_run.claude, scout.first_run.write;"
        "print(json.dumps(sorted(sys.modules)))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    loaded = json.loads(out.strip().splitlines()[-1])
    hit = [m for m in loaded if m.startswith(BANNED)]
    assert hit == []
