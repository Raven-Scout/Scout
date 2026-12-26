"""The plugin for Agnes: the folder `.github/scripts/build-agnes-plugin.sh` makes, and the workflow that publishes it.

The build downloads its pinned packages from PyPI, so the tests that use it need a network.
"""

from __future__ import annotations

import email
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

import scout
from tests.unit import test_hosted_finish as finished
from tests.unit import test_hosted_prepare as prepared

REPO = Path(__file__).resolve().parents[4]
SCRIPT = ".github/scripts/build-agnes-plugin.sh"
REQUIREMENTS = REPO / ".github/scripts/agnes-plugin-requirements.txt"
TOOLS = REPO / ".github/scripts/agnes-plugin-build-tools.txt"
WORKFLOW = REPO / ".github/workflows/agnes-plugin.yml"
INPUTS = ("plugin/agnes", "plugin/phases", "plugin/engine/scout", "plugin/.claude-plugin", ".github/scripts")
LEFT_OUT = {"watchdog"}  # only the laptop's file watcher imports it


def _git(repo: Path, *args: str) -> str:
    identity = ["-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-c", "commit.gpgsign=false"]
    done = subprocess.run(["git", "-C", str(repo), *identity, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _checkout(repo: Path) -> Path:
    """A repository of its own with this checkout's inputs as its one commit, uncommitted changes included."""
    listed = _git(REPO, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", *INPUTS)
    for rel in filter(None, listed.split("\0")):
        if (REPO / rel).is_file():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO / rel, repo / rel)
    _git(repo.parent, "init", "-q", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "inputs")
    return repo


def _build(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHON": sys.executable}  # a Mac's own python3 is too old for the build tools
    return subprocess.run([str(repo / SCRIPT), *args], env=env, capture_output=True, text=True, check=False)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """``repo/`` and ``plugin/``, the folder built from it. Made once for all of pytest-xdist's workers."""
    base = tmp_path_factory.getbasetemp()
    root = (base.parent if "PYTEST_XDIST_WORKER" in os.environ else base) / "agnes-plugin-build"
    with (root.parent / "agnes-plugin-build.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not (root / "plugin").is_dir():
            shutil.rmtree(root, ignore_errors=True)
            done = _build(_checkout(root / "repo"), str(root / "building"))
            assert done.returncode == 0, done.stdout + done.stderr
            (root / "building").rename(root / "plugin")
    return root


def _files(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


# --- the folder -----------------------------------------------------------------------------------------------


def test_the_folder_holds_its_parts_and_nothing_else(built: Path) -> None:
    names = {name for name in _files(built / "plugin") if not name.startswith("phases/")}
    assert names == {
        ".claude-plugin/marketplace.json",
        ".claude-plugin/plugin.json",
        "BUILT_FROM",
        "bin/scoutctl.pyz",
        "skills/scout-briefing/SKILL.md",
    }


def test_the_phases_and_the_skill_are_the_source(built: Path) -> None:
    assert _files(built / "plugin/phases") == _files(built / "repo/plugin/phases")
    assert _files(built / "plugin/skills") == _files(built / "repo/plugin/agnes/skills")


def test_the_manifests_carry_the_engines_version_and_name_the_folder(built: Path) -> None:
    plugin = json.loads((built / "plugin/.claude-plugin/plugin.json").read_text(encoding="utf-8"))
    market = json.loads((built / "plugin/.claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    (entry,) = market["plugins"]
    assert plugin["version"] == entry["version"] == scout.__version__
    assert (entry["name"], entry["source"]) == (plugin["name"], "./")
    assert plugin["name"] != "scout", "an instance can serve the whole plugin too"


def test_built_from_names_the_commit(built: Path) -> None:
    assert (built / "plugin/BUILT_FROM").read_text(encoding="utf-8") == _git(built / "repo", "rev-parse", "HEAD") + "\n"


def test_the_zip_holds_the_engine_and_nothing_compiled(built: Path) -> None:
    with zipfile.ZipFile(built / "plugin/bin/scoutctl.pyz") as packed:
        names = packed.namelist()
        engine = {n: packed.read(n) for n in names if n.startswith("site-packages/scout/") and not n.endswith("/")}
    assert [n for n in names if re.search(r"\.(so|dylib|pyd|pyc)(\.|$)", n)] == []
    assert [n for n in names if n.startswith("site-packages/watchdog")] == []
    source = _files(built / "repo/plugin/engine/scout")
    assert engine == {f"site-packages/scout/{name}": data for name, data in source.items()}


@pytest.mark.parametrize("machine", ["x86_64", "aarch64"])
@pytest.mark.parametrize("python", ["3.11", "3.12", "3.13"])
def test_the_zip_holds_what_its_packages_need(built: Path, python: str, machine: str) -> None:
    """Asked of every Python the engine supports: the build runs on one, and pip would only look at that."""
    with zipfile.ZipFile(built / "plugin/bin/scoutctl.pyz") as packed:
        about = [email.message_from_bytes(packed.read(n)) for n in packed.namelist() if n.endswith("-info/METADATA")]
    bundled = {canonicalize_name(m["Name"]): m for m in about}
    on = {
        "python_version": python,
        "python_full_version": f"{python}.0",
        "sys_platform": "linux",
        "platform_system": "Linux",
        "platform_machine": machine,
        "os_name": "posix",
        "implementation_name": "cpython",
        "platform_python_implementation": "CPython",
    }
    project = tomllib.loads((REPO / "plugin/engine/pyproject.toml").read_text(encoding="utf-8"))["project"]
    engine = [r for r in map(Requirement, project["dependencies"]) if r.name not in LEFT_OUT]
    extras = {canonicalize_name(r.name): r.extras for r in engine}
    needs = [("scout", r) for r in engine]
    for name, package in bundled.items():
        for line in package.get_all("Requires-Dist", []):
            need = Requirement(line)
            if not need.marker or any(need.marker.evaluate({**on, "extra": e}) for e in ("", *extras.get(name, ()))):
                needs.append((name, need))

    def is_met(need: Requirement) -> bool:
        package = bundled.get(canonicalize_name(need.name))
        return package is not None and package["Version"] in need.specifier

    assert [f"{name} needs {need}" for name, need in needs if not is_met(need)] == []
    too_new = [n for n, m in bundled.items() if f"{python}.0" not in SpecifierSet(m["Requires-Python"] or "")]
    assert too_new == [], f"these don't run on Python {python}"


def test_no_marketplace_of_this_repository_lists_it(built: Path) -> None:
    name = json.loads((built / "plugin/.claude-plugin/plugin.json").read_text(encoding="utf-8"))["name"]
    for rel in (".claude-plugin/marketplace.json", "plugin/.claude-plugin/marketplace.json"):
        assert name not in [p["name"] for p in json.loads((REPO / rel).read_text(encoding="utf-8"))["plugins"]], rel


# --- the skill, run as it is written --------------------------------------------------------------------------


def _session(built: Path, tmp_path: Path) -> tuple[Path, str]:
    """The folder a session starts in, and the skill as an agent there reads it.

    Agnes puts a path relative to that folder where the skill says ``${CLAUDE_PLUGIN_ROOT}``.
    """
    session = tmp_path / "session"
    shutil.copytree(built / "plugin", session / "plugins/scout")
    skill = (session / "plugins/scout/skills/scout-briefing/SKILL.md").read_text(encoding="utf-8")
    assert len(skill.splitlines()) <= 60
    assert "/tmp/scout" in skill
    return session, skill.replace("${CLAUDE_PLUGIN_ROOT}", "plugins/scout").replace(
        "/tmp/scout", str(tmp_path / "work")
    )


def _commands(skill: str) -> list[str]:
    return [line for block in re.findall(r"```bash\n(.*?)```", skill, re.DOTALL) for line in block.splitlines()]


def _bash(command: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    argv = ["bash", "-c", command]
    return subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, check=False)


def test_the_skill_leads_to_the_posts(built: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    prepared.make_python3(tmp_path, monkeypatch)
    hosted = prepared.make_vault(tmp_path / "hosted")
    session, skill = _session(built, tmp_path)
    notes, out = tmp_path / "work/notes", tmp_path / "work/out"

    def run(command: str, cwd: Path) -> str:
        done = _bash(command, cwd, HOME=str(tmp_path / "home"), AGNES_KNOWLEDGE_REPOSITORY_URL=hosted.as_uri())
        assert done.returncode == 0, f"{command}\n{done.stdout}{done.stderr}"
        return done.stdout

    clone, *steps = _commands(skill)
    run(clone, session)
    assert _git(notes, "rev-parse", "HEAD") == _git(hosted, "rev-parse", "HEAD")
    answers = [json.loads(run(step, session)) for step in steps]
    assert [a["step"] for a in answers] == list(prepared.STEPS) and all(a["ok"] for a in answers)
    before, first = skill.split("\n## 1. ")
    assert "use `post_to_conversation`, without `final`" in before, "a run can fail before it reads instructions.md"
    assert "hosted finish" not in first and "posts/" not in first, "instructions.md orders both, and once is enough"
    assert "don't post anything a second time" in first
    # What the skill leaves to instructions.md, from the folder that text says to run every command in.
    text = (out / "instructions.md").read_text(encoding="utf-8")
    assert "Run every command from the notes folder" in text
    (finish,) = re.findall(r"^Run `(.+ hosted finish .+?)`", text, re.MULTILINE)
    finished._files(out)
    assert json.loads(run(finish, notes))["ok"]
    assert [p.name for p in sorted((out / "posts").iterdir())] == ["01.md", "02.md"]


def test_the_skill_covers_a_command_that_stops_before_it_can_answer(built: Path, tmp_path: Path) -> None:
    session, skill = _session(built, tmp_path)
    (tmp_path / "file").write_text("")
    home = tmp_path / "file/home"  # nobody can make this folder, root included
    for command in _commands(skill)[1:]:
        done = _bash(command, session, HOME=str(home))
        assert done.returncode != 0 and done.stdout == "", "no line of JSON"
        assert str(tmp_path / "file") in done.stderr.splitlines()[-1], "the last line says what is wrong"
    (rule,) = [line for line in skill.splitlines() if line.startswith("A command that prints no line of JSON")]
    assert "once more" in rule and "the last line of its error" in rule and "stop" in rule


# --- what the build refuses -----------------------------------------------------------------------------------


@pytest.fixture
def small(tmp_path: Path) -> Path:
    """A checkout with no engine: every refusal below comes before anything is downloaded."""
    repo = tmp_path / "repo"
    (repo / SCRIPT).parent.mkdir(parents=True)
    shutil.copy2(REPO / SCRIPT, repo / SCRIPT)
    return repo


def test_a_folder_that_is_no_git_checkout_is_refused(small: Path, tmp_path: Path) -> None:
    done = _build(small, str(tmp_path / "out"))
    assert done.returncode == 1 and "no commit" in done.stderr
    assert not (tmp_path / "out").exists()


def test_a_commit_without_the_plugin_or_an_unknown_one_is_refused(small: Path, tmp_path: Path) -> None:
    _git(tmp_path, "init", "-q", str(small))
    _git(small, "add", "-A")
    _git(small, "commit", "-qm", "before the plugin")
    for args, why in (((), "plugin/agnes"), (("no-such-ref",), "no commit at no-such-ref")):
        done = _build(small, str(tmp_path / "out"), *args)
        assert done.returncode == 1 and why in done.stderr, done.stderr
        assert not (tmp_path / "out").exists()


def test_a_folder_with_something_in_it_is_refused(small: Path, tmp_path: Path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out/mine.txt").write_text("mine")
    done = _build(small, str(tmp_path / "out"))
    assert done.returncode == 1 and "isn't empty" in done.stderr
    assert _files(tmp_path / "out") == {"mine.txt": b"mine"}


# --- the pinned packages --------------------------------------------------------------------------------------


def _pins(path: Path) -> dict[str, Version]:
    pins = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n    --hash=sha256:", path.read_text(encoding="utf-8"), re.MULTILINE)
    return {name: Version(version) for name, version in pins}


def test_the_pins_are_in_the_ranges_of_pyproject() -> None:
    project = tomllib.loads((REPO / "plugin/engine/pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = {r.name: r for r in map(Requirement, project["dependencies"])}
    pins = _pins(REQUIREMENTS)
    assert wanted.keys() - pins.keys() == LEFT_OUT
    assert {name: str(v) for name, v in pins.items() if name in wanted and v not in wanted[name].specifier} == {}


@pytest.mark.parametrize("path", [REQUIREMENTS, TOOLS], ids=lambda p: p.stem)
def test_every_requirement_is_one_version_with_a_hash(path: Path) -> None:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if re.match(r"[^\s#]", ln)]
    assert lines and len(lines) == len(_pins(path))


# --- the workflow --------------------------------------------------------------------------------------------


def _workflow() -> dict[Any, Any]:
    return dict(yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))


def test_only_the_job_that_pushes_may_write() -> None:
    flow = _workflow()
    assert flow["permissions"] == {"contents": "read"}
    assert set(flow[True]) == {"push", "workflow_dispatch"} and flow[True]["push"] == {"branches": ["stable"]}
    may_write = {name: job["permissions"] for name, job in flow["jobs"].items() if "permissions" in job}
    assert may_write == {"publish": {"contents": "write"}}
    publish = json.dumps(flow["jobs"]["publish"])
    assert "pip" not in publish and "build-agnes-plugin.sh" not in publish, "no downloaded code beside the token"
    assert "secrets." not in WORKFLOW.read_text(encoding="utf-8")


def _step(job: str, name: str, cwd: Path, env: Mapping[str, str]) -> subprocess.CompletedProcess[str]:
    flow = _workflow()
    assert flow["defaults"] == {"run": {"shell": "bash"}}, "without it GitHub runs a step without pipefail"
    (run,) = (s["run"] for s in flow["jobs"][job]["steps"] if s.get("name") == name)
    argv = ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", run]
    return subprocess.run(argv, cwd=cwd, env={**os.environ, **env}, capture_output=True, text=True, check=False)


class _Release:
    """A remote whose ``stable`` has no plugin/agnes, the runner's checkout of it, and the runner's own folder."""

    def __init__(self, root: Path) -> None:
        self.root, self.origin, self.clone, self.runner = root, root / "origin.git", root / "clone", root / "runner"
        _git(root, "init", "-q", "--bare", "-b", "stable", "origin.git")
        _git(root, "clone", "-q", str(self.origin), "clone")
        self.release()

    def release(self) -> str:
        _git(self.clone, "commit", "-qm", "a release", "--allow-empty")
        _git(self.clone, "push", "-q", "origin", "HEAD:refs/heads/stable")
        return _git(self.clone, "rev-parse", "HEAD")

    def tar(self, version: str, commit: str, change: Callable[[Path], object] = lambda plugin: None) -> None:
        """What the build job hands over, in the folder the workflow downloads it to, next to checkout's token."""
        shutil.rmtree(self.runner, ignore_errors=True)
        build = self.root / "build"
        shutil.rmtree(build, ignore_errors=True)
        plugin = build / "agnes-plugin"
        (plugin / ".claude-plugin").mkdir(parents=True)
        (plugin / ".claude-plugin/plugin.json").write_text(json.dumps({"version": version}))
        (plugin / "BUILT_FROM").write_text(commit + "\n")
        (plugin / "run.sh").write_text("#!/bin/sh\n")
        (plugin / "run.sh").chmod(0o755)
        change(plugin)
        steps = _workflow()["jobs"]["publish"]["steps"]
        (to,) = (s["with"]["path"] for s in steps if "download-artifact" in s.get("uses", ""))
        download = Path(to.replace("${{ runner.temp }}", str(self.runner)))
        download.mkdir(parents=True)
        subprocess.run(["tar", "-cf", download / "agnes-plugin.tar", "-C", build, *os.listdir(build)], check=True)
        (self.runner / "git-credentials-1.config").write_text("a stand-in for the token")

    def publish(self) -> subprocess.CompletedProcess[str]:
        env = {"RUNNER_TEMP": str(self.runner), "GITHUB_STEP_SUMMARY": str(self.root / "summary")}
        done = _step("publish", "Unpack", self.clone, env)
        if done.returncode == 0:
            done = _step("publish", "Commit and push", self.clone, env)
        return done

    def published(self) -> list[str]:
        """The branch's commits, the newest first."""
        if not _git(self.origin, "branch", "--list", "agnes-plugin"):
            return []
        return _git(self.origin, "rev-list", "agnes-plugin").splitlines()


@pytest.fixture
def github(tmp_path: Path) -> _Release:
    return _Release(tmp_path)


def test_a_release_without_the_plugin_publishes_nothing(github: _Release) -> None:
    result = github.root / "output"
    done = _step("build", "Build the plugin", github.clone, {"GITHUB_OUTPUT": str(result), "RUNNER_TEMP": "/nowhere"})
    assert done.returncode == 0 and "no plugin/agnes" in done.stdout
    assert result.read_text() == "built=false\n"
    assert _workflow()["jobs"]["publish"]["if"] == "needs.build.outputs.built == 'true'"


def test_each_release_adds_one_commit_to_the_branch(github: _Release) -> None:
    def publish(version: str, commit: str) -> list[str]:
        github.tar(version, commit)
        done = github.publish()
        assert done.returncode == 0, done.stdout + done.stderr
        return github.published()

    old = _git(github.clone, "rev-parse", "HEAD")
    (first,) = publish("1.0.0", old)
    assert _git(github.origin, "ls-tree", "-r", "--format=%(objectmode) %(path)", first).splitlines() == [
        "100644 .claude-plugin/plugin.json",
        "100644 BUILT_FROM",
        "100755 run.sh",
    ]
    assert publish("1.0.0", old) == [first], "nothing new, no commit"
    new = github.release()
    second, *before = publish("1.0.1", new)
    assert before == [first]
    message = _git(github.origin, "log", "-1", "--format=%B", second)
    assert "v1.0.1" in message and new in message
    assert _git(github.clone, "status", "--porcelain") == ""
    # The old run's publish job, started again by hand.
    github.tar("1.0.0", old)
    done = github.publish()
    assert done.returncode == 0 and old in done.stdout and new in done.stdout
    assert github.published() == [second, first]


def _is_the_runners_folder(plugin: Path) -> None:
    for path in list(plugin.iterdir()):
        path.rename(plugin.parent / path.name)
    plugin.rmdir()
    plugin.symlink_to(".")


def _built_from_is_the_token(plugin: Path) -> None:
    (plugin / "BUILT_FROM").unlink()
    (plugin / "BUILT_FROM").symlink_to("../../git-credentials-1.config")


CROOKED: dict[str, Callable[[Path], object]] = {
    "the folder is a link": _is_the_runners_folder,
    "the folder is a file": lambda plugin: (shutil.rmtree(plugin), plugin.write_text("x")),
    "a link in it": lambda plugin: (plugin / "token").symlink_to("../git-credentials-1.config"),
    "a link the job itself reads": _built_from_is_the_token,
    "a repository in it": lambda plugin: (
        _git(plugin, "init", "-q", "inner"),
        _git(plugin / "inner", "commit", "-qm", "x", "--allow-empty"),
    ),
}


@pytest.mark.parametrize("name", CROOKED)
def test_a_build_with_anything_but_files_is_not_published(github: _Release, name: str) -> None:
    """The build job runs downloaded code; the job with the token takes nothing but plain files from it."""
    github.tar("1.0.0", _git(github.clone, "rev-parse", "HEAD"), CROOKED[name])
    done = github.publish()
    assert github.published() == []
    assert done.returncode != 0 and "stand-in" not in done.stdout + done.stderr
    assert "::error::" in done.stdout
