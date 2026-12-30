"""`scoutctl hosted prepare`: what an agent on Agnes finds when it starts a briefing, and when it must not start."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipapp
import zipfile
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from typer.testing import CliRunner

import scout
from scout import repo_sync
from scout.cli import app
from scout.hooks import kb_pre_filter
from scout.hosted import prepare as hosted_prepare
from scout.kb import read as kb_read
from scout.kb.privacy import load_policy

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
    return make_vault(tmp_path / "notes")


def make_vault(root: Path) -> Path:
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
    return make_python3(tmp_path, monkeypatch)


def make_python3(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shim = folder / "bin" / "python3"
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
    assert "report" not in answer["message"], "the agent posts a message: SKILL.md doesn't say what reporting is"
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


def _linked(name: str) -> Callable[[Path], object]:
    return lambda vault: (vault / name).symlink_to(vault / "knowledge-base", target_is_directory=True)


ZONE = "timezone: Europe/Prague"
REFUSALS = {
    "not a vault": (lambda v: (v / "scout-config.yaml").unlink(), "scout-config.yaml"),
    "half a vault": (lambda v: shutil.rmtree(v / "knowledge-base"), "knowledge-base"),
    # Layout v2 notes keep their scripts in scout/scripts/, so the one in scripts/ isn't the one looked for.
    "layout v2 with no scout-tz.sh": (
        lambda v: (v / "scout" / "brain").mkdir(parents=True),
        "scout/scripts/scout-tz.sh",
    ),
    "not a clone": (lambda v: shutil.rmtree(v / ".git"), "git clone"),
    "an empty clone": (lambda v: (shutil.rmtree(v / ".git"), _git(v, "init", "-q")), "last commit"),
    "an older engine": (_config(scout.__version__, "999.0.0"), "999.0.0"),
    "a broken config": (_config("instance:", "instance: ["), "scout-config.yaml"),
    "no time zone": (_config(ZONE, ""), "no timezone"),
    "an empty time zone": (_config(ZONE, 'timezone: ""'), "no timezone"),
    "an unknown time zone": (_config(ZONE, "timezone: Mars/Olympus"), "Mars/Olympus"),
    "no scout-tz.sh": (lambda v: (v / "scripts" / "scout-tz.sh").unlink(), "scripts/scout-tz.sh"),
    "a scout-tz.sh that can't run": (lambda v: (v / "scripts" / "scout-tz.sh").chmod(0o644), "scripts/scout-tz.sh"),
    "a linked cache folder": (_linked(".scout-cache"), ".scout-cache"),
    "a cache folder that is a file": (lambda v: (v / ".scout-cache").write_text("x"), ".scout-cache"),
    "a linked log folder": (_linked(".scout-logs"), ".scout-logs"),
    "one connector instead of a list": (_config("[slack, github, linear, granola]", "5"), "connectors.enabled"),
    "a name that is a number": (_config("name: Alex Example", "name: 5"), "user.name"),
    "a login that is a number": (_config("alex-example", "5"), "connectors.inputs.github_username"),
    "an unusable local-only list": (
        _config("instance:", "privacy: {local_only_add: old}\ninstance:"),
        "privacy.local_only_add",
    ),
    "a local-only list of numbers": (
        _config("instance:", "privacy: {local_only_add: [5]}\ninstance:"),
        "privacy.local_only_add",
    ),
    "privacy that is text": (_config("instance:", "privacy: old\ninstance:"), "privacy.local_only_add"),
    "two privacy blocks": (
        _config("instance:", "privacy: {local_only_add: [old]}\nprivacy: {local_only_add: []}\ninstance:"),
        "has privacy more than once",
    ),
    "two local-only lists": (
        _config("instance:", "privacy:\n  local_only_add: [old]\n  local_only_add: [new]\ninstance:"),
        "has privacy.local_only_add more than once",
    ),
    "a time zone that is a number": (_config(ZONE, "timezone: 5"), "The timezone in"),
    "a wrong time zone of the user": (_config("user:", "user:\n  timezone: 5"), "The user.timezone in"),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_vault_the_run_cannot_use_is_refused(vault: Path, tmp_path: Path, name: str) -> None:
    change, named = REFUSALS[name]
    change(vault)
    assert named in _refused("check", vault, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_layout_v2_notes_are_read_with_their_scripts_in_scout_scripts(vault: Path, tmp_path: Path) -> None:
    (vault / "scout" / "brain").mkdir(parents=True)
    (vault / "scout" / "brain" / "SKILL.md").write_text("# Scout\n", encoding="utf-8")
    (vault / "scripts").rename(vault / "scout" / "scripts")
    _commit(vault)
    out = tmp_path / "out"
    assert all(_prepare(step, vault, out)["ok"] for step in STEPS)
    briefing = next(p for p in out.rglob("*.md") if "scout-tz.sh" in p.read_text(encoding="utf-8"))
    text = briefing.read_text(encoding="utf-8")
    assert "scout/scripts/scout-tz.sh" in text


@pytest.mark.parametrize(
    "name", ["one connector instead of a list", "an unusable local-only list", "privacy that is text"]
)
def test_a_wrong_setting_is_refused_however_much_else_is_wrong(vault: Path, tmp_path: Path, name: str) -> None:
    """The typed config's list of problems is cut after the first 49, so here the wrong setting isn't on it."""
    config = vault / "scout-config.yaml"
    unknown = "".join(f"unknown_{n}: x\n" for n in range(60))
    config.write_text(unknown + config.read_text(encoding="utf-8"), encoding="utf-8")
    test_a_vault_the_run_cannot_use_is_refused(vault, tmp_path, name)


def test_an_empty_local_only_list_is_no_mistake(vault: Path, tmp_path: Path) -> None:
    _config("instance:", "privacy:\n  local_only_add:\ninstance:")(vault)
    _commit(vault)
    assert _prepare("check", vault, tmp_path / "out")["ok"]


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


def test_a_time_zone_scout_tz_sh_cannot_find_is_refused(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It looks in the system's own data, which can lack what Python has."""
    monkeypatch.setattr(hosted_prepare, "SYSTEM_ZONES", tmp_path)
    assert "Europe/Prague" in _refused("check", vault, tmp_path / "out")


def _privacy(vault: Path, **keys: list[str]) -> None:
    _config("instance:", f"privacy: {json.dumps(keys)}\ninstance:")(vault)
    _commit(vault)


def _synced(vault: Path, copy: Path) -> Path:
    """The copy of ``vault`` that a sync makes for Agnes, cloned to ``copy``."""
    policy = load_policy(vault)
    entries = repo_sync._host_entries_for(policy, repo_sync.LocalOnlyRules.build([policy], ()))
    builder = repo_sync.MirrorBuilder(vault, repo_sync.LocalOnlyRules.build([policy], entries), entries)
    try:
        tree, _ = builder.tree("HEAD", policy)
    finally:
        builder.close()
    _git(vault, "branch", "-f", "copy", _git(vault, "commit-tree", "-m", "sync", tree).strip())
    subprocess.run(["git", "clone", "-q", "-b", "copy", str(vault), str(copy)], check=True)
    return copy


HEALTH = "knowledge-base/health"
# What the owner writes in privacy.local_only_add, a file left in the copy, and the folder the message names.
LOCAL_ONLY: dict[str, tuple[str, str | None, str]] = {
    "a pattern": (f"{HEALTH}/**", f"{HEALTH}/knee.md", HEALTH),
    "in other letters": (f"{HEALTH}/**", "knowledge-base/Health/knee.md", HEALTH),
    "a folder": (HEALTH, f"{HEALTH}/knee.md", HEALTH),
    "a folder with a slash": (f"{HEALTH}/", f"{HEALTH}/knee.md", HEALTH),
    "a name": ("old", "old/knee.md", "old"),
    "a name with a slash": ("old/", "old/knee.md", "old"),
    "a name as a pattern": ("old/**", "old/knee.md", "old"),
    "from here": (f"./{HEALTH}/**", f"{HEALTH}/knee.md", HEALTH),
    "a file": (f"{HEALTH}/knee.md", f"{HEALTH}/knee.md", ""),
    "a pattern without a folder": ("**/knee*", f"{HEALTH}/knee.md", ""),
    "Scout's own folder": (".scout-state/**", ".scout-state/knee.md", ".scout-state"),
    "every JSON file": ("**/*.json", f"{HEALTH}/knee.json", ""),
    "the sync's own file": ("**/privacy*", None, ""),
    "a file only Scout keeps home": ("old/**", None, ""),
}


@pytest.mark.parametrize("name", LOCAL_ONLY)
def test_only_what_a_sync_would_take_out_stops_every_step(vault: Path, tmp_path: Path, name: str) -> None:
    """The labels show such a note to a scheduled run, so the files and the agent's own commands would hold it."""
    pattern, left, folder = LOCAL_ONLY[name]
    for rel in (f"{HEALTH}/knee.md", f"{HEALTH}/shoulder.md"):
        (vault / rel).parent.mkdir(exist_ok=True)
        (vault / rel).write_text("# x\n", encoding="utf-8")
    _privacy(vault, local_only_add=[pattern])
    copy = _synced(vault, tmp_path / "copy")
    assert (copy / repo_sync.POLICY_PATH).is_file()
    if name == "a file only Scout keeps home":
        (copy / ".claude").mkdir()
        (copy / ".claude" / "notes.md").write_text("x", encoding="utf-8")
        _git(copy, "add", "-f", ".claude/notes.md")
        _git(copy, "commit", "-qm", "more")
    _all(copy, tmp_path / "out")
    if left is None:
        return
    (copy / left).parent.mkdir(exist_ok=True)
    (copy / left).write_text("# x\n", encoding="utf-8")
    _git(copy, "add", "-f", left)
    _git(copy, "commit", "-qm", "left")
    for step in STEPS:
        message = _refused(step, copy, tmp_path / "out")
        assert "1 file " in message and "scoutctl repo sync" in message and "knee" not in message
        assert f"such as those in {folder}:" in message if folder else "such as" not in message


@pytest.mark.parametrize("where_it_says_so", ["scout-config.yaml", "the sync's own file"])
def test_a_copy_of_part_of_the_notes_is_a_warning(vault: Path, tmp_path: Path, where_it_says_so: str) -> None:
    _privacy(vault, sync_only=["scout-config.yaml", ".gitignore", "scripts/**", "knowledge-base/projects/**"])
    copy = _synced(vault, tmp_path / "copy")
    assert not (copy / "action-items").exists()
    (copy / "outside.md").write_text("# x\n", encoding="utf-8")
    if where_it_says_so != "scout-config.yaml":
        (copy / "scout-config.yaml").write_text(CONFIG.format(version=scout.__version__), encoding="utf-8")
    _commit(copy)
    _all(copy, tmp_path / "out")
    [warning] = [w for w in _json(tmp_path / "out" / "run.json")["warnings"] if "privacy.sync_only" in w]
    assert "part of the notes" in warning and "may still exist on the owner's computer" in warning


@pytest.mark.parametrize("where", ["knowledge-base", "new/folder", ".git/hooks", "a link"])
def test_an_output_folder_inside_the_notes_is_refused(vault: Path, tmp_path: Path, where: str) -> None:
    out = vault / where
    if where == "a link":
        out = tmp_path / "link"
        out.symlink_to(vault / "action-items", target_is_directory=True)
    for step in STEPS:
        assert "--out" in _refused(step, vault, out)
    assert _git(vault, "status", "--porcelain", "--ignored") == ""


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write to any folder")
@pytest.mark.parametrize("which", ["the output folder", "the notes", ".scout-cache"])
def test_a_folder_that_cannot_be_written_to_is_refused(vault: Path, tmp_path: Path, which: str) -> None:
    locked = {"the output folder": tmp_path / "out", "the notes": vault, ".scout-cache": vault / ".scout-cache"}[which]
    locked.mkdir(exist_ok=True)
    locked.chmod(0o555)
    try:
        for step in STEPS:
            assert "written" in _refused(step, vault, tmp_path / "out")
    finally:
        locked.chmod(0o755)


def test_a_signed_commit_is_read_without_checking_the_signature(vault: Path, tmp_path: Path) -> None:
    gpg = tmp_path / "gpg"
    gpg.write_text(
        f'#!/bin/sh\ncase "$*" in *--verify*) echo "gpg: checked" >&2; touch "{tmp_path}/ran"; exit 1;; esac\n'
        'cat >/dev/null; echo "[GNUPG:] SIG_CREATED " >&2\n'
        "echo '-----BEGIN PGP SIGNATURE-----'; echo x; echo '-----END PGP SIGNATURE-----'\n",
        encoding="utf-8",
    )
    gpg.chmod(0o755)
    for key, value in (("gpg.program", str(gpg)), ("log.showSignature", "true")):
        _git(vault, "config", key, value)
    _git(vault, "commit", "-S", "--allow-empty", "-qm", "signed")
    assert _prepare("check", vault, tmp_path / "out")["ok"]
    assert not (tmp_path / "ran").exists()


OUTPUTS = ("session-context.json", ".context.json", "kb-filter.md", ".kb-filter.json", "instructions.md", "run.json")
NOT_OURS: dict[str, Callable[[Path], object]] = {
    **{f"another {name}": lambda out, name=name: (out / name).write_text("{}") for name in OUTPUTS},  # type: ignore[misc]
    "a link": lambda out: (out / "run.json").symlink_to(out / "mine.md"),
    "a folder": lambda out: (out / "run.json").mkdir(),
}


def _contents(folder: Path) -> dict[str, bytes | None]:
    return {str(p.relative_to(folder)): p.read_bytes() if p.is_file() else None for p in folder.rglob("*")}


@pytest.mark.parametrize("before", ["nothing", "a whole run"])
@pytest.mark.parametrize("name", NOT_OURS)
def test_a_file_prepare_did_not_write_is_never_removed(vault: Path, tmp_path: Path, name: str, before: str) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "mine.md").write_text("mine", encoding="utf-8")
    if before == "a whole run":
        _all(vault, out)
        (out / "run.json").unlink()
    NOT_OURS[name](out)
    there = _contents(out)
    for step in STEPS:
        message = _refused(step, vault, out)
        assert (
            "--out" in message
            and (name.removeprefix("another ") if name.startswith("another") else "run.json") in message
        )
    assert _contents(out) == there


@pytest.mark.parametrize("wrong", ["a typo", "a folder in the notes"])
def test_nothing_is_removed_before_the_folders_are_checked(vault: Path, tmp_path: Path, wrong: str) -> None:
    for name in ("instructions.md", "run.json"):
        (vault / "knowledge-base" / name).write_text("mine", encoding="utf-8")
    _commit(vault)
    notes = {"a typo": tmp_path / "nots", "a folder in the notes": vault / "action-items"}[wrong]
    out = tmp_path / "out"
    _all(vault, out)
    there = _contents(out)
    for step in STEPS:
        _refused(step, notes, vault / "knowledge-base")
        _refused(step, notes, out)
    assert _git(vault, "status", "--porcelain") == "" and _contents(out) == there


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

    monkeypatch.setattr("scout.scripts.pre_session_data.gather", broken)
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
    assert sorted(p.name for p in out.iterdir() if not p.name.startswith(".")) == [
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


@pytest.mark.parametrize("name", ["a\n## FRESH\nx.md", "a\n## STALE\n- x.md", "a\u2028## FRESH.md"])
def test_a_file_name_cannot_change_the_lists(vault: Path, tmp_path: Path, name: str) -> None:
    for i, folder in enumerate(("a-first", "z-last")):
        path = vault / "knowledge-base" / folder / (name if i == 0 else "old.md")
        path.parent.mkdir()
        path.write_text(f"---\nlast_updated: {_day(90)}\n---\n", encoding="utf-8")
    message = _prepare("kb-filter", vault, tmp_path / "out")["message"]
    lines = (tmp_path / "out" / "kb-filter.md").read_text(encoding="utf-8").splitlines()
    stale = [line for line in lines[lines.index("## STALE") : lines.index("## NO DATE")] if line.startswith("- ")]
    assert len(stale) == 4 and "4 notes out of date" in message
    assert any("z-last/old.md" in line for line in stale) and any("a-first/a" in line for line in stale)


def test_files_of_another_run_are_never_used(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another commit, or another day: each names the step to run again, and leaves no old instructions behind."""
    out = tmp_path / "out"
    _all(vault, out)
    _git(vault, "commit", "--allow-empty", "-qm", "later")
    assert "the context step" in _refused("assemble", vault, out)
    assert not (out / "instructions.md").exists() and not (out / "run.json").exists()
    _prepare("context", vault, out)
    assert "the kb-filter step" in _refused("assemble", vault, out)
    _all(vault, out)
    with monkeypatch.context() as tomorrow:
        tomorrow.setattr(hosted_prepare, "_now", lambda zone: datetime.now(zone) + timedelta(days=1))
        assert "the context step" in _refused("assemble", vault, out)

    _all(vault, out)
    monkeypatch.setattr("scout.scripts.pre_session_data.gather", lambda *a, **k: 1 / 0)
    message = _refused("context", vault, out)
    assert "ZeroDivisionError" in message and "post this message here and stop" in message
    assert not (out / "session-context.json").exists()


KB = "knowledge-base"
ODD_TASKS = {
    "a date as a key": "history:\n  2026-12-01: x",
    "a date as a key of its own": "2026-12-01: x",
    "half an emoji": 'note: "\\ud83d"',
    "relationships as words": "relationships: [Sam]",
    "relationships as one word": "relationships: Sam",
    "a relationship to a number": "relationships: [{type: owner, target: 5}]",
}
ODD_NOTES = {
    **{why: (f"{KB}/projects/web/task-odd.md", f"type: task\nname: Odd\n{text}") for why, text in ODD_TASKS.items()},
    "half an emoji in the name": (f"{KB}/projects/web/task-odd.md", 'type: task\nname: "Odd \\ud83d"'),
    "a list as the name": (f"{KB}/people/odd.md", "type: person\nname: [Sam]"),
    "a file name that isn't UTF-8": (os.fsdecode(b"knowledge-base/topics/caf\xe9.md"), "title: x"),
}


@pytest.mark.parametrize("name", ODD_NOTES)
def test_one_odd_note_never_stops_the_briefing(vault: Path, tmp_path: Path, name: str) -> None:
    rel, text = ODD_NOTES[name]
    try:
        (vault / rel).parent.mkdir(exist_ok=True)
        (vault / rel).write_text(f"---\n{text}\n---\n", encoding="utf-8")
    except OSError:
        pytest.skip("this file system has no such names")
    _commit(vault)
    _all(vault, tmp_path / "out")
    context = _json(tmp_path / "out" / "session-context.json")
    assert not [key for key, value in context.items() if value is None]
    names = [str(t["name"]) for t in context["personal_tasks"]]
    assert {"Renew the passport", "Plan the launch"} <= set(names)
    assert "task-odd" not in rel or any(n.startswith("Odd") for n in names)


def test_a_path_python_cannot_encode_is_written_with_a_mark(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Linux allows file names that aren't UTF-8; this stands in for one where the file system doesn't."""
    odd = "knowledge-base/topics/caf\udce9.md"
    monkeypatch.setattr(kb_pre_filter, "classify", lambda *a, **k: ("NO_DATE", {"rel": odd}))
    _prepare("kb-filter", vault, tmp_path / "out")
    assert "caf?.md" in (tmp_path / "out" / "kb-filter.md").read_text(encoding="utf-8")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    assert kb_pre_filter.run("briefing") is not None
    assert "caf?.md" in (vault / ".scout-cache" / "kb-filter.md").read_text(encoding="utf-8")


# Path, bytes, and whether its label is private: frontmatter that can't be read makes it so.
UNUSABLE = {
    "broken YAML": (f"{KB}/projects/web/task-lost.md", b"---\ntype: task\nname: L\nnotes: a: b: c\n---\n", True),
    "not UTF-8": (f"{KB}/projects/web/task-lost.md", b"---\ntype: task\nname: caf\xe9\n---\n", False),
    "with a byte order mark": (
        f"{KB}/projects/web/task-lost.md",
        b"\xef\xbb\xbf---\ntype: task\nname: Lost\n---\n",
        False,
    ),
    "without a name": (f"{KB}/projects/web/task-lost.md", b"---\ntype: task\nstatus: open\n---\n", False),
    "never closed": (f"{KB}/projects/web/task-lost.md", b"---\ntype: task\nname: Lost\n", True),
    "a list as the name": (f"{KB}/people/lost.md", b"---\ntype: person\nname: [Sam]\n---\n", False),
    "a list as the type": (f"{KB}/projects/web/task-lost.md", b"---\ntype: [task]\nname: Lost\n---\n", False),
    "a list of lines as the type": (f"{KB}/projects/web/task-lost.md", b"---\ntype:\n  - task\n---\n", False),
    "a type in other letters": (f"{KB}/projects/web/task-lost.md", b"---\ntype: Task\nname: Lost\n---\n", False),
    "a private one": (f"{KB}/personal/task-lost.md", b"---\ntype: task\nname: L\nnotes: a: b: c\n---\n", True),
}


@pytest.mark.parametrize("name", UNUSABLE)
def test_a_note_the_lists_miss_is_named_in_the_warnings(vault: Path, tmp_path: Path, name: str) -> None:
    rel, data, private = UNUSABLE[name]
    (vault / rel).parent.mkdir(exist_ok=True)
    (vault / rel).write_bytes(data)
    (vault / KB / "topics" / "latin.md").write_bytes(b"# caf\xe9\n")
    for other in ("project-update", "task-list", "[note, topic]", "a task"):
        (vault / KB / "topics" / f"{len(other)}.md").write_text(f"---\ntype: {other}\n---\n", encoding="utf-8")
    _commit(vault)
    _all(vault, tmp_path / "out")
    [warning] = [w for w in _json(tmp_path / "out" / "run.json")["warnings"] if ".md" in w]
    assert warning.startswith("1 note ") and f"{'[private] ' if private else ''}{rel}" in warning
    assert private or "[private]" not in warning
    assert "latin.md" not in warning and "from-agents" not in warning


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
@pytest.mark.parametrize("rel", ["projects/web/task-launch.md", "projects"])
def test_notes_without_read_permission_are_counted(vault: Path, tmp_path: Path, rel: str) -> None:
    for i in range(12):
        (vault / KB / "projects" / "web" / f"task-{i:02}.md").write_text(
            f"---\ntype: task\nname: T{i}\nstatus: open\n---\n", encoding="utf-8"
        )
    _commit(vault)
    locked = vault / KB / rel
    mode = locked.stat().st_mode
    locked.chmod(0)
    try:
        _all(vault, tmp_path / "out")
    finally:
        locked.chmod(mode)
    [warning] = [w for w in _json(tmp_path / "out" / "run.json")["warnings"] if ".md" in w]
    total = 15 if rel == "projects" else 1
    assert warning.startswith(f"{total} note") and warning.count(".md") == min(total, 10)
    assert ("5 more" in warning) is (total == 15)
    assert warning.count("[private]") == min(total, 10), "what can't be read is taken for private"


def test_tasks_with_one_name_are_all_listed(vault: Path, tmp_path: Path) -> None:
    """The graph keeps the last note of a name, and that can be the finished one."""
    for folder, status in (("a", "open"), ("b", "in_progress"), ("z", "done")):
        path = vault / KB / "projects" / folder / "task-call.md"
        path.parent.mkdir()
        path.write_text(
            f"---\ntype: task\nname: Call the bank\nstatus: {status}\nsurface_rule: {{default: do_not_surface}}\n---\n",
            encoding="utf-8",
        )
    second = vault / KB / "projects" / "web" / "web-2.md"
    second.write_text("---\ntype: project\nname: Web\n---\n", encoding="utf-8")
    _commit(vault)
    _all(vault, tmp_path / "out")
    context = _json(tmp_path / "out" / "session-context.json")
    paths = [t["path"] for t in context["personal_tasks"] if t["name"] == "Call the bank"]
    assert paths == [f"{KB}/projects/a/task-call.md", f"{KB}/projects/b/task-call.md"]
    triggers = json.dumps(context["surface_triggers"])
    assert all(path in triggers for path in paths)
    [warning] = [w for w in _json(tmp_path / "out" / "run.json")["warnings"] if ".md" in w]
    assert warning.startswith("1 note ") and "projects/web/web" in warning and "task-call" not in warning


@pytest.mark.parametrize("name", ["123", "2026-12-01"])
def test_people_who_could_not_be_worked_out_are_null(vault: Path, tmp_path: Path, name: str) -> None:
    people = vault / KB / "people"
    people.mkdir()
    (people / "sam.md").write_text("---\ntype: person\nname: Sam Example\n---\n", encoding="utf-8")
    (people / "odd.md").write_text(f"---\ntype: person\nname: {name}\n---\n", encoding="utf-8")
    _commit(vault)
    _all(vault, tmp_path / "out")
    assert _json(tmp_path / "out" / "session-context.json")["people_context"] is None
    warnings = "\n".join(_json(tmp_path / "out" / "run.json")["warnings"])
    assert "people_context" in warnings and "people/odd.md" in warnings


def test_nothing_is_looked_up_outside_the_notes(
    vault: Path, tmp_path: Path, python3: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gh = python3.with_name("gh")
    gh.write_text(f'#!/bin/sh\ntouch "{tmp_path}/gh-ran"\necho "[]"\n', encoding="utf-8")
    gh.chmod(0o755)
    asked: list[object] = []
    monkeypatch.setattr("scout.scripts.pre_session_data.fetch_own_activity", lambda *a, **k: asked.append(a))
    _all(vault, tmp_path / "out")
    assert not (tmp_path / "gh-ran").exists() and not asked


def test_the_reader_of_the_surrounding_session_does_not_count(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCOUT_READER", "agent:invalid")
    _all(vault, tmp_path / "out")
    assert len(_json(tmp_path / "out" / "session-context.json")["personal_tasks"]) == 2
    assert "secret.md" in (tmp_path / "out" / "kb-filter.md").read_text(encoding="utf-8")
    text = (tmp_path / "out" / "instructions.md").read_text(encoding="utf-8")
    assert "env -u SCOUT_READER SCOUT_MODE=briefing" in text


def test_a_zip_in_the_notes_never_becomes_the_agents_command(vault: Path, tmp_path: Path) -> None:
    for name in ("scout.cli", "hosted"):
        with zipfile.ZipFile(vault / name, "w") as z:
            z.writestr("__main__.py", "")
    out = tmp_path / "out"
    for step in STEPS[:3]:
        _prepare(step, vault, out)
    arguments = ["hosted", "prepare", "--vault", str(vault), "--out", str(out), "--trial", "--step", "assemble"]
    for module in (["-m", "scout.cli"], ["-mscout.cli"]):
        subprocess.run([sys.executable, *module, *arguments], cwd=vault, check=True, capture_output=True)
        text = (out / "instructions.md").read_text(encoding="utf-8")
        assert f"{sys.executable} -P -m scout.cli" in text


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


def test_what_the_run_does_without_is_a_warning(vault: Path, tmp_path: Path) -> None:
    (vault / KB / "recurring-tasks").mkdir()
    (vault / KB / "recurring-tasks" / "report.md").write_text("# Report\n", encoding="utf-8")
    _config(f'"{scout.__version__}"', '"99.x"')(vault)
    _all(vault, tmp_path / "out")
    warnings = "\n".join(_json(tmp_path / "out" / "run.json")["warnings"])
    assert "99.x" in warnings and "scripts/recurring-task-status.py" in warnings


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
