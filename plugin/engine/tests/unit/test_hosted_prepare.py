"""`scoutctl hosted prepare`: what an agent on Agnes finds when it starts a briefing, and when it must not start."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipapp
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

import scout
from scout.cli import app
from scout.kb import read as kb_read

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
STEPS = ("check", "context", "kb-filter", "assemble")
PRAGUE = ZoneInfo("Europe/Prague")
CONFIG = """\
instance: {{name: Scout, name_lower: scout}}
user:
  name: Alex Example
timezone: Europe/Prague
connectors:
  enabled: [slack, github, linear, granola]
  inputs: {{user_slack_id: U0EXAMPLE, github_username: alex-example, github_repos: example-org/web}}
plugin: {{version_at_last_update: "{version}"}}
"""


def _day(ago: int) -> str:
    return (datetime.now(PRAGUE) - timedelta(days=ago)).strftime("%Y-%m-%d")


def _notes() -> dict[str, str]:
    kb = "knowledge-base"
    return {
        ".gitignore": (PLUGIN_ROOT / "templates/.gitignore.tmpl").read_text(encoding="utf-8"),
        "scout-config.yaml": CONFIG.format(version=scout.__version__),
        f"{kb}/projects/web/web.md": "---\ntype: project\nname: Web\npriority: 🔴\n"
        f'slack_channels: [{{id: C0123456789, name: "#web"}}]\nlast_updated: {_day(40)}\n---\n# Web\n',
        f"{kb}/topics/fresh.md": f"---\nlast_updated: {_day(0)}\n---\n# Fresh\n",
        f"{kb}/topics/undated.md": "# Undated\n",
        f"{kb}/topics/secret.md": f"---\nvisibility: private\nlast_updated: {_day(90)}\n---\n# Secret\n",
        f"{kb}/personal/task-passport.md": "---\ntype: task\nname: Renew the passport\nstatus: in_progress\n"
        "surface_rule: {default: do_not_surface}\n---\n",
        f"{kb}/projects/web/task-launch.md": "---\ntype: task\nname: Plan the launch\nstatus: open\n---\n",
        f"{kb}/projects/web/task-done.md": "---\ntype: task\nname: Old work\nstatus: Completed\n---\n",
        f"{kb}/from-agents/helper/01J.md": "# A note the owner has not accepted\n",
        f"action-items/action-items-{_day(1)}.md": "# Action items\n\n## 🔴 Urgent\n\n"
        f"- [ ] [#INVOICE] **Pay the invoice** — Sam waits · due {_day(3)}\n",
    }


def _git(vault: Path, *args: str) -> str:
    identity = ["-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-c", "commit.gpgsign=false"]
    proc = subprocess.run(["git", "-C", str(vault), *identity, *args], capture_output=True, text=True, check=True)
    return proc.stdout


def _commit(vault: Path) -> None:
    _git(vault, "add", "-A")
    _git(vault, "commit", "-qm", "notes")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "notes"
    for rel, text in _notes().items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    script = root / "scripts" / "scout-tz.sh"
    script.parent.mkdir()
    template = (PLUGIN_ROOT / "templates/scripts/scout-tz.sh.tmpl").read_text(encoding="utf-8")
    script.write_text(template.replace("{{INSTANCE_NAME}}", "Scout"), encoding="utf-8")
    script.chmod(0o755)
    _git(root, "init", "-q")
    _commit(root)
    return root


@pytest.fixture(autouse=True)
def python3(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The sandbox's ``python3``: the test's own interpreter, which has zone data and PyYAML."""
    shim = tmp_path / "bin" / "python3"
    shim.parent.mkdir()
    _python3(shim, "")
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    return shim


def _python3(shim: Path, first: str) -> None:
    shim.write_text(f'#!/bin/sh\n{first}\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    shim.chmod(0o755)


def _prepare(step: str, vault: Path | str, out: Path | str, *extra: str, trial: bool = True) -> dict[str, Any]:
    argv = ["hosted", "prepare", "--vault", str(vault), "--out", str(out), "--step", step, *extra]
    result = CliRunner().invoke(app, [*argv, "--trial"] if trial else argv)
    line = result.stdout.removesuffix("\n")
    assert "\n" not in line and "Traceback" not in result.output, result.output
    answer = json.loads(line)
    assert set(answer) == {"ok", "step", "next", "message"} and answer["step"] == step
    assert (result.exit_code == 0) is answer["ok"], result.output
    assert answer["message"] and "\n" not in answer["message"]
    return dict(answer)


def _refused(step: str, vault: Path | str, out: Path | str, *extra: str, trial: bool = True) -> str:
    answer = _prepare(step, vault, out, *extra, trial=trial)
    assert answer["ok"] is False and answer["next"] is None
    return str(answer["message"])


def _all(vault: Path, out: Path) -> list[dict[str, Any]]:
    answers = [_prepare(step, vault, out) for step in STEPS]
    assert [a["ok"] for a in answers] == [True] * 4, answers
    return answers


def _json(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_text(encoding="utf-8")))


# --- when the run must not start ------------------------------------------------------------------------------


def _config(old: str, new: str) -> Callable[[Path], object]:
    def change(vault: Path) -> None:
        path = vault / "scout-config.yaml"
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")

    return change


ZONE = "timezone: Europe/Prague"
REFUSALS = {
    "not a vault": (lambda v: (v / "scout-config.yaml").unlink(), "scout-config.yaml"),
    "half a vault": (lambda v: shutil.rmtree(v / "knowledge-base"), "knowledge-base"),
    "the new layout": (lambda v: (v / "scout" / "brain").mkdir(parents=True), "scout/brain"),
    "not a clone": (lambda v: shutil.rmtree(v / ".git"), "git clone"),
    "an empty clone": (lambda v: (shutil.rmtree(v / ".git"), _git(v, "init", "-q")), "last commit"),
    "an older engine": (_config(scout.__version__, "999.0.0"), "999.0.0"),
    "a broken config": (_config("instance:", "instance: ["), "scout-config.yaml"),
    "no time zone": (_config(ZONE, ""), "no timezone"),
    "an empty time zone": (_config(ZONE, 'timezone: ""'), "no timezone"),
    "an unknown time zone": (_config(ZONE, "timezone: Mars/Olympus"), "Mars/Olympus"),
    "no scout-tz.sh": (lambda v: (v / "scripts" / "scout-tz.sh").unlink(), "scripts/scout-tz.sh"),
    "a scout-tz.sh that can't run": (lambda v: (v / "scripts" / "scout-tz.sh").chmod(0o644), "scripts/scout-tz.sh"),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_vault_the_run_cannot_use_is_refused(vault: Path, tmp_path: Path, name: str) -> None:
    change, named = REFUSALS[name]
    change(vault)
    assert named in _refused("check", vault, tmp_path / "out")
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("folder", ["my notes", "notes;x", "notes$(x)", "notes'x", "notes&x"])
def test_a_notes_path_the_shared_commands_cannot_use_is_refused(vault: Path, tmp_path: Path, folder: str) -> None:
    moved = vault.rename(tmp_path / folder)
    assert "space" in _refused("check", moved, tmp_path / "out")


@pytest.mark.parametrize(
    ("first", "named"),
    [
        ('case "$*" in *zoneinfo*) exit 1;; esac', "Europe/Prague"),
        ('case "$*" in *yaml*) exit 1;; esac', "PyYAML"),
        ("exit 127", "python3"),
    ],
    ids=["no zone data", "no PyYAML", "broken"],
)
def test_a_python3_the_agent_cannot_use_is_refused(
    vault: Path, tmp_path: Path, python3: Path, first: str, named: str
) -> None:
    _python3(python3, first)
    assert named in _refused("check", vault, tmp_path / "out")


def test_a_call_that_is_not_right_is_refused(vault: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    for step in STEPS:
        assert "--trial" in _refused(step, vault, out, trial=False)
    assert "--vault" in _refused("check", "", out)
    assert "--out" in _refused("check", vault, "")
    assert "--out" in _refused("check", vault, vault)
    assert "--out" in _refused("check", vault, tmp_path / "a$(b)")
    assert "--out" in _refused("check", vault, vault / "scout-config.yaml")
    assert "check, context, kb-filter, assemble" in _refused("everything", vault, out)
    assert "--plugin-root" in _refused("check", vault, out, "--plugin-root", str(tmp_path))
    assert "context" in _refused("assemble", vault, out)


def test_an_unexpected_error_is_one_sentence_without_the_errors_text(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("a private line of a note")

    monkeypatch.setattr("scout.scripts.pre_session_data.run", broken)
    message = _refused("context", vault, tmp_path / "out")
    assert "RuntimeError" in message and "private line" not in message


# --- what the steps leave ------------------------------------------------------------------------------------


def test_every_step_can_be_repeated_and_changes_nothing_in_the_notes(vault: Path, tmp_path: Path) -> None:
    head, out = _git(vault, "rev-parse", "HEAD"), tmp_path / "out folder"
    environment = dict(os.environ)
    for _ in range(2):
        assert [a["next"] for a in _all(vault, out)] == ["context", "kb-filter", "assemble", None]
        assert _git(vault, "status", "--porcelain", "--ignored") == "!! .scout-cache/\n"
        assert _git(vault, "rev-parse", "HEAD") == head
    assert sorted(p.name for p in out.iterdir()) == [
        "instructions.md",
        "kb-filter.md",
        "run.json",
        "session-context.json",
    ]
    assert dict(os.environ) == environment


def test_the_session_context_holds_only_what_the_briefing_uses(vault: Path, tmp_path: Path) -> None:
    _all(vault, tmp_path / "out")
    context = _json(tmp_path / "out" / "session-context.json")
    lines = (tmp_path / "out" / "session-context.json").read_text(encoding="utf-8").splitlines()
    assert len(lines) < 60, "one line per entry: the agent reads the whole file"
    unavailable = {"pr_authored", "pr_review_requested", "linear_own_activity", "linear_assigned_due"}
    assert {k for k, v in context.items() if v == "unavailable"} == unavailable
    assert set(context) - unavailable == {
        "generated_at",
        "past_due_source",
        "past_due_tasks",
        "surface_triggers",
        "red_project_channels",
        "people_context",
        "personal_tasks",
    }
    assert context["generated_at"][:10] == _day(0)
    assert context["past_due_source"] == _day(1)
    assert [t["tag"] for t in context["past_due_tasks"]] == ["INVOICE"]
    assert {(t["name"], t["visibility"]) for t in context["personal_tasks"]} == {
        ("Renew the passport", "private"),
        ("Plan the launch", "normal"),
    }
    assert context["surface_triggers"]["muted"] == ["knowledge-base/personal/task-passport.md"]
    assert context["red_project_channels"][0]["channels"] == [{"id": "C0123456789", "name": "#web"}]


def test_kb_filter_lists_the_stale_and_undated_notes_with_their_labels(vault: Path, tmp_path: Path) -> None:
    _all(vault, tmp_path / "out")
    text = (tmp_path / "out" / "kb-filter.md").read_text(encoding="utf-8")
    parts = dict(re.findall(r"^## (.+)\n((?:(?!## ).*\n)*)", text, flags=re.MULTILINE))
    assert list(parts) == ["STALE", "NO DATE"]
    assert re.findall(r"^- (.*?\.md)", parts["STALE"], flags=re.MULTILINE) == [
        "**knowledge-base/projects/web/web.md",
        "[private] **knowledge-base/topics/secret.md",
    ]
    assert "- knowledge-base/topics/undated.md" in parts["NO DATE"].splitlines()
    assert "fresh" not in text.lower()

    for rel in ("projects", "topics"):
        shutil.rmtree(vault / "knowledge-base" / rel)
    _prepare("kb-filter", vault, tmp_path / "out")
    text = (tmp_path / "out" / "kb-filter.md").read_text(encoding="utf-8")
    assert text.endswith("## STALE\n\nNone.\n\n## NO DATE\n\nNone.\n")


def test_run_json_says_what_the_run_works_from(vault: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    last = _all(vault, out)[-1]
    run = _json(out / "run.json")
    assert set(run) == {
        "notes_commit",
        "notes_committed_at",
        "engine_version",
        "timezone",
        "connectors",
        "warnings",
    }
    assert run["notes_commit"] == _git(vault, "rev-parse", "HEAD").strip()
    committed = datetime.fromisoformat(run["notes_committed_at"])
    assert committed == datetime.fromisoformat(_git(vault, "log", "-1", "--format=%cI").strip())
    assert committed.utcoffset() == committed.astimezone(PRAGUE).utcoffset()
    assert (run["engine_version"], run["timezone"]) == (scout.__version__, "Europe/Prague")
    assert run["connectors"] == ["github", "linear", "slack"]
    assert len(run["warnings"]) == 1 and "granola" in run["warnings"][0]
    assert run["warnings"][0] in last["message"]


def test_what_could_not_be_worked_out_is_null_and_named(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Never an empty list, which would read as "nothing is open"."""

    def broken(*args: object, **kwargs: object) -> None:
        raise ValueError("no graph")

    monkeypatch.setattr(kb_read, "load_graph", broken)
    monkeypatch.setattr("scout.action_items.past_due.past_due_tasks", broken)
    _config(f'"{scout.__version__}"', '""')(vault)
    _all(vault, tmp_path / "out")
    context = _json(tmp_path / "out" / "session-context.json")
    lost = {"past_due_tasks", "personal_tasks", "people_context", "red_project_channels", "surface_triggers"}
    assert {k for k, v in context.items() if v is None} == lost
    warnings = "\n".join(_json(tmp_path / "out" / "run.json")["warnings"])
    assert all(key in warnings for key in lost)
    assert "Scout version" in warnings


def test_a_time_zone_under_user_counts_too(vault: Path, tmp_path: Path) -> None:
    """scripts/scout-tz.sh reads it first."""
    _config("  name: Alex Example\n", "  name: Alex Example\n  timezone: Asia/Tokyo\n")(vault)
    _all(vault, tmp_path / "out")
    assert _json(tmp_path / "out" / "run.json")["timezone"] == "Asia/Tokyo"
    assert "Asia/Tokyo" in (tmp_path / "out" / "instructions.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("packed", [False, True], ids=["installed", "one file"])
def test_the_instructions_give_commands_that_work(vault: Path, tmp_path: Path, packed: bool) -> None:
    """As the agent runs them: from the notes folder, in a shell that knows nothing of Scout. A scheduled run never
    reads a note from an agent before the owner accepts it, so that note shows who the reader is."""
    out = tmp_path / "out folder"
    _all(vault, out)
    if packed:
        plugin = tmp_path / "plugin (copy)"
        shutil.copytree(PLUGIN_ROOT / "phases", plugin / "phases")
        source = tmp_path / "source"
        source.mkdir()
        (source / "__main__.py").write_text("from scout.cli import main\nmain()\n", encoding="utf-8")
        (plugin / "bin").mkdir()
        packed_file = plugin / "bin" / "scoutctl.pyz"
        zipapp.create_archive(source, packed_file)
        step = ["hosted", "prepare", "--vault", str(vault), "--out", str(out), "--trial", "--step", "assemble"]
        subprocess.run([sys.executable, str(packed_file), *step], check=True, capture_output=True)
    text = (out / "instructions.md").read_text(encoding="utf-8")
    assert ("scoutctl.pyz" in text) is packed
    command = re.search(r"^- `(.+) kb read <path>`", text, flags=re.MULTILINE)
    assert command, text[:4000]

    def read(rel: str) -> subprocess.CompletedProcess[str]:
        line = f"{command[1]} kb read knowledge-base/{rel}"
        return subprocess.run(["sh", "-c", line], cwd=vault, capture_output=True, text=True, check=False)

    assert "# Undated" in read("topics/undated.md").stdout
    hidden = read("from-agents/helper/01J.md")
    assert hidden.returncode != 0 and "not accepted" not in hidden.stdout
    assert f'--out "{out}" --trial' in text
