"""The Linux run view as a model (spec 2026-12-22): which path a run gets how, held to the macOS rules.

Nothing here starts bubblewrap, so it runs on every platform; tests/integration/test_linux_view_kernel.py asks the
kernel.
"""

from __future__ import annotations

import functools
import json
import os
from pathlib import Path

import pytest

from scout import id_map
from scout.kb import hook_paths
from scout.sandbox import backend, integrity, launch, linux_names, linux_view, replay
from scout.sandbox import profile as sbx
from scout.sandbox.linux_view import Plan
from scout.sandbox.profile import ProfileError, Rule


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path.resolve() / "home"
    (home / ".claude" / "projects").mkdir(parents=True)
    (home / ".scout-secrets").mkdir()
    (home / ".scout-secrets" / "telegram-bot-token").write_text("x\n")
    return home


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    vault = tmp_path.resolve() / "vault"
    for d in (".git/hooks", "notes", "scripts", ".scout-state"):
        (vault / d).mkdir(parents=True)
    (vault / "inbox.md").write_text("x\n")
    (vault / "scout-config.yaml").write_text("x: 1\n")
    hook_paths._ROOTS_CACHE.clear()
    linux_view.prepare_vault(vault)
    return vault


@pytest.fixture
def env(home: Path) -> dict[str, str]:
    return {"HOME": str(home), "PATH": "/usr/bin:/bin"}


def _plan(vault: Path, env: dict[str, str]) -> Plan:
    return linux_view.build_plan(vault, env, model=True)


# -- the plan ----------------------------------------------------------------------------------------------------


def test_where_a_run_may_write(vault: Path, home: Path, env: dict[str, str]) -> None:
    plan = _plan(vault, env)
    allowed = (
        "notes/n.md",
        "knowledge-base/x/n.md",
        "action-items/a.md",
        ".scout-logs/l",
        ".scout-cache/c",
        "inbox.md",
        ".scout-state/id-map.json",
        ".scout-state/broker-queue/q",
        ".scout-state/planning-log.jsonl",
    )
    refused = ("new.md", ".mcp.json", ".claude/settings.json", ".git/config", "scripts/x", "scout-config.yaml",
               ".scout-state/schedule.yaml", ".scout-state/new", "action-items/render.py",
               "knowledge-base/from-agents/n.md", ".scout-cache/research-history.json")  # fmt: skip
    assert {p: linux_view.decide(plan, str(vault / p)) for p in allowed} == dict.fromkeys(allowed, "allow")
    assert {p: linux_view.decide(plan, str(vault / p)) for p in refused} == dict.fromkeys(refused, "deny")
    assert linux_view.decide(plan, str(home / ".claude/projects/p/s.jsonl")) == "allow"
    assert linux_view.decide(plan, str(home / ".claude/settings.json")) == "deny"
    assert linux_view.decide(plan, str(home / ".bashrc")) == "deny"


def test_on_layout_v2_a_run_writes_its_records_and_never_the_scripts_beside_them(
    vault: Path, env: dict[str, str]
) -> None:
    for d in ("scout/brain", "scout/scripts", "scout/hooks", "scout/runners", "scout/records"):
        (vault / d).mkdir(parents=True)
    hook_paths._ROOTS_CACHE.clear()
    plan = _plan(vault, env)
    allowed = ("scout/records/session-log/2026-12.md", "knowledge-base/work/projects/p/p.md")
    refused = ("scout/scripts/x", "scout/scripts/scoutctl", "scout/hooks/x.sh", "scout/runners/run-scout.sh")
    assert {p: linux_view.decide(plan, str(vault / p)) for p in allowed} == dict.fromkeys(allowed, "allow")
    assert {p: linux_view.decide(plan, str(vault / p)) for p in refused} == dict.fromkeys(refused, "deny")


def test_a_file_edited_in_place_cant_be_replaced(vault: Path, env: dict[str, str]) -> None:
    plan = _plan(vault, env)
    assert not linux_view.creates(plan, str(vault / "inbox.md"))
    assert linux_view.creates(plan, str(vault / "notes" / "n.md"))


def test_a_secret_is_a_stand_in_and_an_unlisted_home_file_is_absent(
    vault: Path, home: Path, env: dict[str, str]
) -> None:
    (home / ".some-tool-login").write_text("x\n")
    plan = _plan(vault, env)
    token = str(home / ".scout-secrets" / "telegram-bot-token")
    assert plan.entries[token] == "mask"
    assert linux_view.decide(plan, token, "read") == "deny"
    assert linux_view.nearest(plan, str(home / ".some-tool-login")) == (str(home), "empty")


def test_the_links_from_the_virtualenvs_python_to_the_real_one_are_there(
    vault: Path, home: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # As uv installs it. Some Pythons give only the real folder as their prefix, so the link between isn't a root.
    real, minor = home / "py" / "cpython-3.11.18", home / "py" / "cpython-3.11"
    (real / "bin").mkdir(parents=True)
    (real / "bin" / "python3.11").touch()
    minor.symlink_to(real)
    exe = home / "venv" / "bin" / "python"
    exe.parent.mkdir(parents=True)
    exe.symlink_to(minor / "bin" / "python3.11")
    for name, value in {
        "prefix": home / "venv",
        "base_prefix": real,
        "base_exec_prefix": real,
        "executable": exe,
    }.items():
        monkeypatch.setattr(f"sys.{name}", str(value))
    hook_paths._ROOTS_CACHE.clear()
    plan = _plan(vault, env)
    hook_paths._ROOTS_CACHE.clear()
    assert plan.links[str(minor)] == str(real)
    assert linux_view.decide(plan, str(real / "bin" / "python3.11"), "read") == "allow"


def test_a_folder_that_holds_a_read_only_path_is_pinned(vault: Path, env: dict[str, str]) -> None:
    (vault / "notes" / "a" / "b" / ".git").mkdir(parents=True)
    plan = _plan(vault, env)
    assert plan.entries[str(vault / "notes/a/b/.git")] == "ro"
    for folder in ("notes/a", "notes/a/b", "knowledge-base/ontology", "notes"):
        assert linux_view.decide(plan, str(vault / folder), "unlink") == "deny", folder
        assert linux_view.decide(plan, str(vault / folder / "x")) == "allow", folder


def test_a_vault_below_a_temp_folder_cant_be_shadowed() -> None:
    entries = {"/": "empty", "/tmp": "tmp", "/tmp/a/b/vault": "ro"}
    linux_view._pin_in_temp(entries)
    assert entries["/tmp/a"] == entries["/tmp/a/b"] == "empty"


def test_it_round_trips_and_refuses_what_isnt_a_plan(vault: Path, env: dict[str, str]) -> None:
    plan = _plan(vault, env)
    text = plan.dumps()
    assert linux_view.is_plan(text) and linux_view.loads(text) == plan
    assert text.startswith('{"scout_linux_view":')  # how claude-with-retry.sh tells it from an SBPL profile
    assert not linux_view.is_plan("(version 1)\n")
    bad = [
        "", "[]", "{}", text.replace('"scout_linux_view":1', '"scout_linux_view":2'),
        json.dumps({linux_view.KEY: 1, "vault": "/v", "entries": {"/v/../x": "rw"}, "links": {}}),
        json.dumps({linux_view.KEY: 1, "vault": "/v", "entries": {"/v": "all"}, "links": {}}),
    ]  # fmt: skip
    for case in bad:
        with pytest.raises(ProfileError):
            linux_view.loads(case)


def test_other_runtimes_are_refused(vault: Path, env: dict[str, str]) -> None:
    with pytest.raises(ProfileError, match="codex"):
        linux_view.build_plan(vault, env, runtime_id="codex", model=True)


def test_a_linked_note_folder_is_refused(vault: Path, env: dict[str, str], tmp_path: Path) -> None:
    (vault / ".scout-logs").rmdir()
    (vault / ".scout-logs").symlink_to(tmp_path)
    with pytest.raises(ProfileError, match=".scout-logs in the vault is a link"):
        _plan(vault, env)


def test_a_root_file_with_a_second_name_isnt_writable(vault: Path, env: dict[str, str]) -> None:
    os.link(vault / "inbox.md", vault / "scripts" / "other")
    assert linux_view.decide(_plan(vault, env), str(vault / "inbox.md")) == "deny"


# -- held to the rules ---------------------------------------------------------------------------------------------

_BASE = {"/": "empty", "/v": "ro", "/v/notes": "rw"}


@pytest.mark.parametrize(
    "rule",
    [
        Rule("deny", "file-write*", "literal", "/v/notes/protected.py"),
        Rule("deny", "file-write*", "subpath", "/v/notes/owner"),
        Rule("deny", "file-write*", "subpath", "/v"),
    ],
)
def test_a_denied_path_the_view_would_open_fails_the_build(rule: Rule) -> None:
    with pytest.raises(ProfileError, match="let a run write a protected path"):
        linux_view.check(Plan("/v", _BASE), [rule])


def test_the_check_reads_the_rules_as_macos_does() -> None:
    plan = Plan("/v", _BASE)
    allowed_back = [Rule("deny", "file-write*", "subpath", "/v"), Rule("allow", "file-write*", "subpath", "/v/notes")]
    linux_view.check(plan, allowed_back)
    linux_view.check(plan, [Rule("deny", "file-write*", "regex", r"/\.claude(/|$)")])  # a name: spec §6.4


def test_a_denied_read_the_view_would_show_fails_the_build(tmp_path: Path) -> None:
    key = tmp_path.resolve() / "key"
    key.write_text("x")
    plan = Plan("/v", {"/": "empty", str(key.parent): "ro"})
    with pytest.raises(ProfileError, match="read a protected path"):
        linux_view.check(plan, [Rule("deny", "file-read-data", "literal", str(key))])


def test_a_hidden_path_in_a_folder_that_is_shown_fails_the_build(tmp_path: Path) -> None:
    """Covered by a mount or not there yet: the owner's next save would show it to the run."""
    key = tmp_path / "keys" / "credentials"
    rules = [Rule("deny", "file-read-data", "literal", str(key))]
    for kind in ("ro", "ro-try", "rw"):
        plan = Plan("/v", {"/": "empty", str(key.parent): kind, str(key): "mask"})
        with pytest.raises(ProfileError, match="once the owner replaces it"):
            linux_view.check(plan, rules)
    linux_view.check(Plan("/v", {"/": "empty", str(key.parent): "empty"}), rules)
    # A hidden folder in the vault's root is covered whole; a hidden file there isn't.
    held = [Rule("deny", "file-read-data", "subpath", "/v/keys")]
    linux_view.check(Plan("/v", {"/": "empty", "/v": "ro", "/v/keys": "empty"}), held)
    with pytest.raises(ProfileError, match="once the owner replaces it"):
        linux_view.check(Plan("/v", {"/": "empty", "/v": "ro", "/v/keys": "mask"}), held)


def test_a_folder_with_something_hidden_is_listed_out(vault: Path, home: Path, env: dict[str, str]) -> None:
    git = home / ".config" / "git"
    (git / "more").mkdir(parents=True)
    for name in ("config", "credentials"):
        (git / name).write_text("x\n")
    (git / "ignore").symlink_to(git / "more")
    (vault / ".scout-inbox" / "agents").mkdir()
    (vault / ".scout-inbox" / "other").mkdir()
    plan = _plan(vault, env)
    assert plan.entries[str(git)] == "empty" and plan.links[str(git / "ignore")] == str(git / "more")
    assert plan.entries[str(git / "config")] == plan.entries[str(git / "more")] == "ro-try"
    assert str(git / "credentials") not in plan.entries
    inbox = vault / ".scout-inbox"
    assert plan.entries[str(inbox)] == "empty" and plan.entries[str(inbox / "other")] == "rw"
    assert linux_view.decide(plan, str(inbox / "agents" / "x"), "read") == "deny"


def test_a_folder_that_could_be_moved_away_fails_the_build(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    (root / "a").mkdir()
    plan = Plan("/v", {"/": "empty", str(root): "rw"})
    with pytest.raises(ProfileError, match="move a folder"):
        linux_view.check(plan, [Rule("deny", "file-write-unlink", "literal", str(root / "a"))])


# -- what must exist -------------------------------------------------------------------------------------------------


def test_the_files_made_for_the_view_read_as_absent_or_as_the_plugins_own(tmp_path: Path) -> None:
    from scout import repo_research

    vault = tmp_path.resolve() / "v"
    (vault / ".git").mkdir(parents=True)
    made = linux_view.prepare_vault(vault)
    assert set(linux_view.PLACEHOLDERS) <= set(made)
    assert linux_view.prepare_vault(vault) == []  # settled
    assert list((vault / "knowledge-base" / "from-agents").iterdir()) == []
    assert id_map.IdMap.load(vault).in_use_prefixes() == set()
    assert (vault / ".scout-state" / "planning-log.jsonl").read_text() == ""
    templates = Path(__file__).parents[3] / "templates"
    for rel in ("action-items/render.py", "knowledge-base/ontology/__init__.py"):
        assert (vault / rel).read_text() == (templates / rel).read_text()
    empty = repo_research.history_holds_notes(vault)
    (vault / repo_research.HISTORY_CACHE_REL).unlink()
    assert repo_research.history_holds_notes(vault) == empty


def test_it_follows_no_link_to_make_them(tmp_path: Path) -> None:
    vault, elsewhere = tmp_path / "v", tmp_path / "e"
    vault.mkdir()
    elsewhere.mkdir()
    (vault / ".scout-state").symlink_to(elsewhere)
    with pytest.raises(ProfileError):
        linux_view.prepare_vault(vault)
    assert list(elsewhere.iterdir()) == []


def test_the_id_map_is_saved_in_place_where_its_folder_is_read_only(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno

    ids = id_map.IdMap.load(vault)
    for n in range(3):
        ids.register(id_map.IdMapEntry(f"U{n}", f"P{n}", "t", "f.md", n))
    ids.save()

    def refuse(**_kw: object) -> None:
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr(id_map.tempfile, "mkstemp", refuse)
    path = vault / ".scout-state" / "id-map.json"
    inode = path.stat().st_ino
    fewer = id_map.IdMap(vault, {"U1": id_map.IdMapEntry("U1", "P1", "t", "f.md", 1)})
    fewer.save()  # shorter than what was there: nothing of it is left behind
    assert path.stat().st_ino == inode and id_map.IdMap.load(vault).in_use_prefixes() == {"P1"}
    path.unlink()
    with pytest.raises(OSError):
        fewer.save()


# -- off unless asked ------------------------------------------------------------------------------------------------


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(linux_view, "user_namespaces_blocked", lambda: None)
    monkeypatch.setattr(linux_view, "self_test", lambda plan: None)
    # These also run on a Mac, whose disk ignores case, which a real view refuses.
    monkeypatch.setattr(linux_view, "build_plan", functools.partial(linux_view.build_plan, model=True))


def test_off_by_default_and_a_run_is_as_it_was(linux: None, vault: Path, env: dict[str, str]) -> None:
    before = sorted(p for p in vault.rglob("*"))
    got = launch.prepare(vault, env)
    assert (got.status, got.reason, got.profile) == ("unavailable", "no OS write sandbox for linux yet", "")
    assert launch.settle_names(vault, env) == [] and sorted(vault.rglob("*")) == before


def test_turned_on_it_is_the_runs_profile(linux: None, vault: Path, env: dict[str, str]) -> None:
    launch.set_linux_view(True, env)
    got = launch.prepare(vault, env)
    assert got.status == "enforced", got.reason
    assert linux_view.is_plan(got.profile)
    launch.set_switch(False, env)  # the owner's `sandbox off` wins
    assert launch.prepare(vault, env).status == "off" and not launch.runs_get_linux_view(env)


@pytest.mark.parametrize(
    ("name", "value", "status"),
    [
        ("bwrap_path", None, "unavailable"),
        ("user_namespaces_blocked", "blocked", "unavailable"),
        ("self_test", "it let a hidden file be read", "failed"),
    ],
)
def test_statuses(
    linux: None,
    vault: Path,
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str | None,
    status: str,
) -> None:
    launch.set_linux_view(True, env)
    monkeypatch.setattr(linux_view, name, lambda *a, **k: value)
    got = launch.prepare(vault, env)
    assert got.status == status and got.profile == ""
    assert (value or "bwrap") in got.reason


def test_only_runs_get_it(linux: None, env: dict[str, str]) -> None:
    launch.set_linux_view(True, env)
    assert backend.current() == backend.NoSandbox("linux")  # the Lab, the gate probe, the note-read counter
    assert backend.for_run("linux", linux_view_on=False) == backend.NoSandbox("linux")
    assert backend.for_run("linux", linux_view_on=True) == backend.Bubblewrap()
    assert isinstance(backend.for_run("darwin", linux_view_on=True), backend.SandboxExec)
    assert backend.for_profile('{"scout_linux_view":1}') == backend.Bubblewrap()
    assert backend.for_profile("(version 1)") == backend.NoSandbox("linux")


# -- names left after a run -------------------------------------------------------------------------------------------


def test_only_what_is_new_is_moved_and_only_after_a_run(vault: Path, env: dict[str, str]) -> None:
    (vault / "notes" / "mine" / ".claude").mkdir(parents=True)
    assert linux_names.before_run(vault, env) == []
    (vault / "notes" / "theirs").mkdir()
    (vault / "notes" / "theirs" / ".mcp.json").write_text("{}")
    assert linux_names.after_run(vault, env) == []  # no session was started: it is the owner's
    assert linux_names.before_run(vault, env) == []
    linux_names.start(vault, env)
    (vault / "notes" / "new" / ".claude").mkdir(parents=True)
    (vault / "notes" / "theirs" / ".mcp.json").unlink()
    (vault / "notes" / "theirs" / ".mcp.json").symlink_to("/etc/passwd")  # the same name, another thing
    moved = linux_names.after_run(vault, env)
    assert sorted(m.rel for m in moved) == ["notes/new/.claude", "notes/theirs/.mcp.json"]
    assert all(m.to for m in moved) and (vault / "notes/mine/.claude").is_dir()
    assert not os.path.lexists(vault / "notes/theirs/.mcp.json")


def test_a_name_that_cant_be_moved_stops_the_next_run(
    vault: Path, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    linux_names.before_run(vault, env)
    linux_names.start(vault, env)
    (vault / "notes" / ".claude").mkdir()

    def refuse(*_a: object) -> None:
        raise OSError("no space")

    with monkeypatch.context() as m:
        m.setattr(linux_names.shutil, "move", refuse)
        assert "couldn't move notes/.claude" in linux_names.after_run(vault, env)[0].line()
        with pytest.raises(ProfileError):
            linux_names.before_run(vault, env)
    assert [x.rel for x in linux_names.before_run(vault, env)] == ["notes/.claude"]


def test_a_left_name_is_a_finding_in_the_integrity_result() -> None:
    clean = integrity.Result("clean")
    clean.add_names([])
    assert clean.exit_code == 0
    clean.add_names(["integrity check: moved x"])
    assert clean.exit_code == 10
    assert clean.lines() == ["integrity check: moved x", "integrity check: protected tracked files unchanged"]
    worse = integrity.Result("unrestored", changed={"refs/tags/t": ["a"]}, unrestored=["refs/tags/t"])
    worse.add_names(["integrity check: moved x"])
    assert worse.exit_code == 11


# -- replay ----------------------------------------------------------------------------------------------------------


def test_the_replay_counts_what_only_linux_refuses(
    vault: Path, home: Path, env: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(home))
    calls = [
        ("Write", {"file_path": str(vault / "notes" / "n.md")}),
        ("Write", {"file_path": str(vault / "new.md")}),
        ("Edit", {"file_path": str(vault / "inbox.md")}),
        ("Bash", {"command": "sed -i s/a/b/ inbox.md"}),
        ("Bash", {"command": "echo x >> inbox.md"}),
        ("Write", {"file_path": str(home / "somewhere.txt")}),
        ("Read", {"file_path": str(home / "somewhere.txt")}),
        ("Write", {"file_path": str(vault / ".git" / "config")}),  # refused on both
    ]
    rows = [{"type": "user", "entrypoint": "sdk-cli"}]
    rows += [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t", "name": n, "input": i}]}}
        for n, i in calls
    ]
    project = tmp_path / "project"
    project.mkdir()
    (project / "s.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    report = replay.replay(project, vault, linux=True)
    assert report["linux"]["writes_only_linux_refuses"] == {
        "a file in the vault root": 1,
        "a root file, if this command replaces it instead of editing it": 1,
        "the home folder": 1,
    }
    assert report["linux"]["reads_only_linux_refuses"] == {"the home folder": 1}
    assert report["linux"]["calls_only_linux_refuses"] == 4
    assert "on Linux only: 4 calls" in replay.format_report(report)
    assert "linux" not in replay.replay(project, vault)
    assert str(vault) not in json.dumps(report["linux"])  # places, never paths


def test_the_rules_module_still_decides_alone(vault: Path, env: dict[str, str]) -> None:
    """The plan is built from the macOS rules and doesn't change them."""
    before = sbx.build_rules(vault, env)
    _plan(vault, env)
    assert sbx.build_rules(vault, env) == before
