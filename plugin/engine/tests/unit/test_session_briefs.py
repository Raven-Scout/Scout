"""Session briefs: matched to a prompt, handed over once, never in a run, and never in a prompt's way."""

from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import session_briefs as sb
from scout.cli import app
from scout.hooks import session_brief as hook
from scout.hooks.kb_read_gate import decide
from scout.kb import hook_paths

PLUGIN = Path(__file__).resolve().parents[3]
CONFIG = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
NOTE = "knowledge-base/projects/acme/acme.md"
SECRET = "knowledge-base/people/sam.md"
ACME = f"---\nfor: [Acme, Acme Corp]\nfolders: [acme-app]\n---\nRead first: `{NOTE}`.\n"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "vault"
    for rel, text in {
        "scout-config.yaml": "schema_version: 1\n",
        NOTE: "---\nname: acme\n---\n# Acme\n",
        SECRET: "---\nname: sam\nvisibility: private\n---\n# Sam\n",
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    for key in ("SCOUT_MODE", "SCOUT_READER", "CLAUDE_CODE_REMOTE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    return root.resolve()


def _fire(prompt: str = "", *, session: str = "s1", cwd: str = "/work/other", **more: str) -> str | None:
    payload = {"session_id": session, "cwd": cwd, "hook_event_name": "UserPromptSubmit", "prompt": prompt, **more}
    out = hook.run(stdin=io.StringIO(json.dumps(payload)))
    if out is None:
        return None
    assert set(out) == {"hookSpecificOutput"}  # never a decision: the prompt always goes through
    assert out["hookSpecificOutput"]["hookEventName"] == payload["hook_event_name"]
    return str(out["hookSpecificOutput"]["additionalContext"])


def test_a_prompt_that_names_the_client_gets_the_brief_once_per_session(vault: Path) -> None:
    sb.add(vault, "acme", ACME)
    assert _fire("Fix the login test") is None
    text = _fire("Draft a reply to ACME's question")
    assert text and NOTE in text and str(vault) in text and "the prompt names Acme" in text
    assert _fire("And another for Acme") is None
    assert _fire("Acme again", session="s2")
    rows = [json.loads(x) for x in (vault / ".scout-logs" / sb.LOG_NAME).read_text().splitlines()]
    assert [(r["session_id"], r["brief"], r["why"]) for r in rows] == [
        ("s1", "acme", "prompt"),
        ("s2", "acme", "prompt"),
    ]
    assert "reply" not in json.dumps(rows)


@pytest.mark.parametrize(
    ("prompt", "named"),
    [
        ("the acme corp\ndeck", True),
        ("acme-app is down", True),
        ("(Acme)", True),
        ("acmeology", False),
        ("macme", False),
    ],
)
def test_a_name_matches_as_a_word(prompt: str, named: bool) -> None:
    assert bool(sb.match([sb.parse("acme", ACME)], prompt, None)) is named


def test_a_folder_brings_the_brief_without_a_name(vault: Path) -> None:
    sb.add(vault, "acme", ACME)
    text = _fire("Fix the login test", cwd="/work/Acme-App/src")
    assert text and "works in acme-app" in text


def test_after_a_compaction_the_session_gets_what_it_had(vault: Path) -> None:
    sb.add(vault, "acme", ACME)
    compact = {"hook_event_name": "SessionStart", "source": "compact"}
    assert _fire(**compact) is None
    _fire("Acme")
    assert NOTE in (_fire(**compact) or "")
    assert NOTE in (_fire(**compact) or "")
    assert _fire(hook_event_name="SessionStart", source="startup") is None


@pytest.mark.parametrize(
    "env",
    [
        {"SCOUT_MODE": "dreaming"},
        {"SCOUT_READER": "delegate:helper"},
        {"SCOUT_READER": ""},
        {"CLAUDE_CODE_REMOTE": "true"},
    ],
)
def test_runs_and_cloud_sessions_get_none(vault: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> None:
    sb.add(vault, "acme", ACME)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert _fire("Acme") is None


def test_a_run_prompt_without_a_runner_gets_none(vault: Path) -> None:
    sb.add(vault, "acme", ACME)
    assert _fire("Your run mode is `morning-briefing`. Acme is a client.") is None


def test_private_and_missing_notes_are_said_and_nothing_is_relaxed(vault: Path) -> None:
    sb.add(vault, "acme", f"---\nfor: Acme\n---\n`{vault}/{SECRET}`, `{NOTE}` and `knowledge-base/topics/gone.md`.\n")
    for session, cwd, start in (("out", "/work/other", "Closed to"), ("in", str(vault), "Private, so")):
        text = _fire("Acme", session=session, cwd=cwd) or ""
        assert ("--reader elsewhere" in text) is (session == "out")
        (held,) = [x for x in text.splitlines() if x.startswith(start)]
        assert SECRET in held and NOTE not in held
        (gone,) = [x for x in text.splitlines() if x.startswith("No longer")]
        assert "gone.md" in gone and NOTE not in gone


def test_the_largest_briefs_fit_the_hook_limit(vault: Path) -> None:
    for name in ("acme", "beta", "gamma"):
        sb.add(vault, name, f"---\nfor: [{name}]\n---\n{'x' * sb.MAX_CHARS}")
    text = _fire("acme beta gamma") or ""
    assert "about gamma" not in text and "about beta" in text
    assert len(text) < 10_000
    assert "about gamma" in (_fire("gamma") or "")


@pytest.mark.parametrize(
    "raw",
    ["no settings", "---\nx: 1\n---\ntext", "---\nfor: [ab]\n---\ntext", "---\nfor: Acme\n---\n",
     "---\nfor: {a: 1}\n---\nt",     "---\nfor: [Acme\n---\nt", "---\nfolders: [/work/acme]\n---\nt",
     f"---\nfor: Acme\n---\n{'x' * (sb.MAX_CHARS + 1)}"],
)  # fmt: skip
def test_a_brief_that_cannot_work_is_refused_and_skipped(vault: Path, raw: str) -> None:
    with pytest.raises(sb.BriefError):
        sb.add(vault, "bad", raw)
    sb.add(vault, "acme", ACME)
    (sb.folder(vault) / "bad.md").write_text(raw, encoding="utf-8")
    briefs, problems = sb.load(vault)
    assert [b.name for b in briefs] == ["acme"] and list(problems) == ["bad.md"]


def test_a_run_cannot_write_one(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(sb.BriefError, match="scheduled run"):
        sb.add(vault, "acme", ACME, {"SCOUT_MODE": "dreaming"})
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    target = {"file_path": str(vault / ".scout-state" / "session-briefs" / "x.md"), "content": "x"}
    reason = decide({"tool_name": "Write", "tool_input": target, "cwd": str(vault)}, reader="autonomous")
    assert reason and "session briefs" in str(reason)
    assert sb.FOLDER == hook_paths.SESSION_BRIEFS_DIRNAME


def test_bad_payloads_add_nothing(vault: Path) -> None:
    sb.add(vault, "acme", ACME)
    for raw in ("", "[]", "{}", '{"session_id": 3, "prompt": "Acme"}', '{"session_id": "s", "prompt": ["Acme"]}'):
        assert hook.run(stdin=io.StringIO(raw)) is None


def _entry(event: str) -> str:
    (group,) = CONFIG[event]
    (entry,) = group["hooks"]
    return str(entry["command"])


def _shell(command: str, root: Path, vault: Path | None, home: Path, **env: str) -> subprocess.CompletedProcess[str]:
    base = {"PATH": "/usr/bin:/bin", "HOME": str(home), "CLAUDE_PLUGIN_ROOT": str(root), **env}
    if vault is not None:
        base["SCOUT_DATA_DIR"] = str(vault)
    payload = json.dumps({"session_id": "s1", "cwd": "/", "hook_event_name": "UserPromptSubmit", "prompt": "Acme"})
    return subprocess.run(
        ["/bin/sh", "-c", command], env=base, input=payload, capture_output=True, text=True, timeout=60
    )


@pytest.fixture
def fake_plugin(tmp_path: Path) -> Path:
    """The real shell stage with an engine that says it was started, and exits 2 as one that lacks this hook does."""
    root = tmp_path / "plugin"
    (root / "hooks").mkdir(parents=True)
    (root / "hooks" / "prefilter.sh").write_text((PLUGIN / "hooks" / "prefilter.sh").read_text(encoding="utf-8"))
    (root / "engine" / "bin").mkdir(parents=True)
    engine = root / "engine" / "bin" / "scoutctl"
    engine.write_text('#!/bin/sh\necho "STARTED $*"\nexit 2\n')
    engine.chmod(0o755)
    return root


@pytest.mark.parametrize("event", ["UserPromptSubmit", "SessionStart"])
def test_the_entry_never_discards_a_prompt(vault: Path, fake_plugin: Path, tmp_path: Path, event: str) -> None:
    sb.add(vault, "acme", ACME)
    script = fake_plugin / "hooks" / "prefilter.sh"
    whole = script.read_text()
    for text in (whole, whole[: len(whole) // 2], "", "kill -9 $$\n"):
        script.write_text(text)
        out = _shell(_entry(event), fake_plugin, vault, tmp_path)
        assert (out.returncode, out.stdout) == (0, "STARTED hook session-brief\n"), out
    (fake_plugin / "engine" / "bin" / "scoutctl").unlink()
    assert _shell(_entry(event), fake_plugin, vault, tmp_path).returncode == 0


def test_the_shell_starts_python_only_for_a_vault_with_briefs(vault: Path, fake_plugin: Path, tmp_path: Path) -> None:
    command, home = _entry("UserPromptSubmit"), tmp_path / "home"
    pointer = home / ".local" / "state" / "scout" / "engine.json"
    pointer.parent.mkdir(parents=True)

    def started(where: Path | None, **env: str) -> bool:
        out = _shell(command, fake_plugin, where, home, **env)
        assert out.returncode == 0 and not out.stderr, out
        return "STARTED" in out.stdout

    assert not started(vault) and not started(None)
    sb.add(vault, "acme", ACME)
    assert started(vault) and not started(None)
    assert not started(vault, SCOUT_MODE="dreaming") and not started(vault, CLAUDE_CODE_REMOTE="true")
    pointer.write_text(json.dumps({"schema_version": 1, "vault": str(vault), "python": "/x"}, indent=2))
    assert started(None)
    pointer.write_text(json.dumps({"python": "/x", "vault": str(vault)}))
    assert started(None)
    pointer.write_text(json.dumps({"vault": str(tmp_path)}))
    assert not started(None)
    pointer.unlink()
    (home / "Scout").symlink_to(vault)
    assert started(None)


def test_the_real_entry_hands_it_over(vault: Path, tmp_path: Path) -> None:
    sb.add(vault, "acme", ACME)
    out = _shell(_entry("UserPromptSubmit"), PLUGIN, vault, tmp_path)
    assert out.returncode == 0, out
    assert NOTE in json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]


def test_the_commands(vault: Path, tmp_path: Path) -> None:
    runner, file = CliRunner(), tmp_path / "acme.md"
    file.write_text(ACME, encoding="utf-8")

    def run(*args: str, code: int = 0) -> str:
        res = runner.invoke(app, ["briefs", *args])
        assert res.exit_code == code, res.output
        return res.output

    assert "No session briefs" in run("list")
    assert "Kept acme" in run("add", str(file))
    run("add", str(file), code=1)
    run("add", str(file), "--replace")
    assert NOTE in run("try", "a note to Acme") and "Nothing" in run("try", "hello")
    assert NOTE in run("try", "hello", "--folder", "/work/acme-app")
    _fire("Acme")
    assert json.loads(run("list", "--json"))["briefs"][0]["sessions"] == 1
    assert "given to 1 session" in run("list")
    run("remove", "acme")
    run("add", str(file), "--for", "Acme", code=1)
    file.write_text("# Acme\n\nA client.\n", encoding="utf-8")
    run("add", str(file), code=1)
    run("add", str(file), "--for", "Acme", "--for", "Ac: me", "--folder", "acme-app")
    assert sb.load(vault)[0][0].words == ("Acme", "Ac: me")
    run("remove", "acme")
    run("remove", "acme", code=1)
    run("remove", "../x", code=1)


def test_what_cannot_be_read_is_skipped_or_held_back(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(sb.BriefError, match="can't be a brief's name"):
        sb.add(vault, "No Good", ACME)
    with pytest.raises(sb.BriefError, match="key: value"):
        sb.parse("acme", "---\n- Acme\n---\ntext")
    sb.add(vault, "acme", ACME)
    (sb.folder(vault) / "link.md").symlink_to(sb.folder(vault) / "acme.md")
    briefs, problems = sb.load(vault)
    assert [b.name for b in briefs] == ["acme"] and "can't be read" in problems["link.md"]

    def broken(*_: object) -> None:
        raise ValueError("no policy")

    monkeypatch.setattr("scout.kb.privacy.load_policy", broken)
    (closed,) = [x for x in (_fire("Acme") or "").splitlines() if x.startswith("Closed to")]
    assert NOTE in closed  # a note that can't be labelled counts as private


def test_no_vault_means_no_brief(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("SCOUT_MODE", "SCOUT_READER", "CLAUDE_CODE_REMOTE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "gone"))
    assert _fire("Acme") is None
    res = CliRunner().invoke(app, ["briefs", "list"])
    assert res.exit_code == 1 and "not a Scout vault" in res.output


def test_the_hook_prints_its_json_through_either_entry(vault: Path) -> None:
    from scout.hooks.__main__ import main

    sb.add(vault, "acme", ACME)
    payload = {"session_id": "cli", "cwd": "/work/other", "hook_event_name": "UserPromptSubmit", "prompt": "Acme"}
    res = CliRunner().invoke(app, ["hook", "session-brief"], input=json.dumps(payload))
    assert res.exit_code == 0 and NOTE in json.loads(res.output)["hookSpecificOutput"]["additionalContext"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert main(["session-brief"]) == 0  # had already: nothing to print


def test_the_list_names_what_is_gone_or_unusable(vault: Path, tmp_path: Path) -> None:
    file = tmp_path / "beta.md"
    file.write_text("Read `knowledge-base/topics/gone.md`.\n", encoding="utf-8")
    res = CliRunner().invoke(app, ["briefs", "add", str(file), "--for", "Beta"])
    assert res.exit_code == 0 and "gone.md isn't in the vault" in res.output
    (sb.folder(vault) / "bad.md").write_text("no settings", encoding="utf-8")
    listed = CliRunner().invoke(app, ["briefs", "list"]).output
    assert "gone.md isn't in the vault" in listed and "bad.md: not used" in listed


def test_a_brief_stays_out_of_the_vaults_git(vault: Path) -> None:
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    sb.add(vault, "other", "---\nfor: [Other]\n---\nRead this.\n")
    subprocess.run(["git", "-C", str(vault), "add", "-A"], check=True)
    staged = subprocess.run(["git", "-C", str(vault), "ls-files"], check=True, capture_output=True, text=True).stdout
    assert "session-briefs" not in staged
    assert "other" in [b.name for b in sb.load(vault)[0]]
