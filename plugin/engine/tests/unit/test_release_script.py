"""Behaviour tests for scripts/release.sh. Every signing/publishing tool is a stub (release_harness)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scout.scripts import release_notes, versioning
from tests.unit.release_harness import REAL_REPO, REQUIRED_CI, ci_runs, make_repo, write_ci

_DEV_VENV = "(cd plugin/engine && uv venv --python 3.12 && uv pip install -e '.[dev]')"


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout.strip()


def _arg_after(line: str, flag: str) -> str:
    words = line.split()
    return words[words.index(flag) + 1]


def _staged_paths(script: Path) -> set[str]:
    """Every path in the script's `git -C "$REPO_ROOT" add …` command, backslash continuations included."""
    m = re.search(r'git -C "\$REPO_ROOT" add((?:[^\n]*\\\n)*[^\n]*)', script.read_text(encoding="utf-8"))
    assert m, script
    return set(m.group(1).replace("\\\n", " ").split())


def test_release_scripts_stage_every_file_versioning_rewrites():
    """`versioning set/bump` rewrites the project file too; a script that doesn't stage it commits drift."""
    rewritten = {
        ("plugin/" if kind == versioning._PLUGIN else "") + rel for _l, kind, rel, _rx, _e in versioning._TARGETS
    }
    assert "apps/macos/Scout.xcodeproj/project.pbxproj" in rewritten
    script = REAL_REPO / "scripts/release.sh"
    missing = rewritten - _staged_paths(script)
    assert not missing, f"{script.relative_to(REAL_REPO)} does not stage {sorted(missing)}"


def test_harness_shadows_every_signing_and_publishing_tool(tmp_path):
    r = make_repo(tmp_path)
    for tool in ("gh", "xcodebuild", "codesign", "xcrun", "spctl", "hdiutil", "ditto", "security"):
        found = shutil.which(tool, path=r.env["PATH"])
        assert found and found.startswith(str(tmp_path / "stubs")), tool


def test_prepare_bumps_every_version_file_and_both_changelogs(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "release/v0.15.0"  # feat: since plugin/v0.14.0
    assert _git(r.root, "log", "-1", "--format=%s") == "release: v0.15.0"
    pbx = (r.root / "apps/macos/Scout.xcodeproj/project.pbxproj").read_text()
    assert pbx.count("MARKETING_VERSION = 0.15.0;") == 4
    for rel in (
        "plugin/.claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        "plugin/.claude-plugin/marketplace.json",
    ):
        assert '"0.15.0"' in (r.root / rel).read_text()
    # The release commit carries every bumped file: nothing is left modified after it.
    assert _git(r.root, "status", "--porcelain", "--untracked-files=no") == ""
    for rel in ("plugin/CHANGELOG.md", "apps/macos/CHANGELOG.md"):
        text = (r.root / rel).read_text()
        assert "## [0.15.0] - " in text and "[Unreleased]" not in text


def _fragments(r, files: dict[str, str], *, branch="main"):
    """Commit changelog fragments on `branch` and push it, as merged PRs would leave them."""
    for rel, text in files.items():
        (r.root / rel).write_text(text, encoding="utf-8")
    _git(r.root, "add", "-A")
    _git(r.root, "commit", "-q", "-m", "docs: changelog fragments")
    _git(r.root, "push", "-q", "origin", branch)


_SEVERAL = {
    "plugin/changelog.d/b-later.fixed.md": "- plugin fix B\n",
    "plugin/changelog.d/a-first.fixed.md": "- plugin fix A\n  - its detail\n",
    "plugin/changelog.d/a-first.added.md": "- plugin feature A\n",
    "plugin/changelog.d/c-sec.security.md": "- plugin hardening\n",
    "apps/macos/changelog.d/d-app.removed.md": "- app removal\n",
    "apps/macos/changelog.d/e-app.added.md": "- app feature E\n",
}


def test_prepare_assembles_the_fragments_of_both_changelogs(tmp_path):
    """Several sections in both changelogs, beside the seed's own fragments, ordered by file name."""
    r = make_repo(tmp_path)
    _fragments(r, _SEVERAL)
    done = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    plugin = release_notes.extract_section((r.root / "plugin/CHANGELOG.md").read_text(encoding="utf-8"), "0.15.0")
    assert plugin == (
        "### Added\n- plugin feature A\n- a plugin thing\n\n"
        "### Fixed\n- plugin fix A\n  - its detail\n- plugin fix B\n\n"
        "### Security\n- plugin hardening"
    )
    app = release_notes.extract_section((r.root / "apps/macos/CHANGELOG.md").read_text(encoding="utf-8"), "0.15.0")
    assert app == "### Added\n- app feature E\n- an app thing\n\n### Removed\n- app removal"
    for rel in ("plugin/CHANGELOG.md", "apps/macos/CHANGELOG.md"):
        assert "[Unreleased]" not in (r.root / rel).read_text(encoding="utf-8")
    # The release commit deletes every fragment it assembled, and only those; the READMEs stay.
    deleted = _git(r.root, "show", "--name-only", "--diff-filter=D", "--format=", "HEAD").split()
    seeds = ["plugin/changelog.d/seed.added.md", "apps/macos/changelog.d/seed.added.md"]
    assert sorted(deleted) == sorted([*_SEVERAL, *seeds])
    assert _git(r.root, "ls-files", "plugin/changelog.d", "apps/macos/changelog.d").split() == [
        "apps/macos/changelog.d/README.md",
        "plugin/changelog.d/README.md",
    ]
    assert _git(r.root, "status", "--porcelain") == ""
    notes = (r.root / ".release" / "notes-v0.15.0.md").read_text(encoding="utf-8")
    assert "- plugin fix B" in notes and "- app removal" in notes and "- a plugin thing" in notes


def test_prepare_writes_the_section_above_the_previous_release(tmp_path):
    r = make_repo(tmp_path)
    for rel in ("plugin/CHANGELOG.md", "apps/macos/CHANGELOG.md"):
        (r.root / rel).write_text("# Changelog\n\nProse.\n\n## [0.14.0] - 2026-01-01\n\n- old\n")
    _git(r.root, "rm", "-q", "apps/macos/changelog.d/seed.added.md")
    _fragments(r, {"plugin/changelog.d/only.fixed.md": "- the only fix\n"})
    done = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    plugin = (r.root / "plugin/CHANGELOG.md").read_text(encoding="utf-8")
    date = plugin.split("## [0.15.0] - ")[1].split("\n")[0]
    assert plugin == (
        f"# Changelog\n\nProse.\n\n## [0.15.0] - {date}\n\n### Added\n- a plugin thing\n\n"
        "### Fixed\n- the only fix\n\n## [0.14.0] - 2026-01-01\n\n- old\n"
    )
    app = (r.root / "apps/macos/CHANGELOG.md").read_text(encoding="utf-8")
    assert release_notes.extract_section(app, "0.15.0") == ""  # an empty app section is allowed, as before
    assert release_notes.extract_section(app, "0.14.0") == "- old"


def test_prepare_refuses_an_unreleased_heading_before_branching(tmp_path):
    """An old PR that re-adds `## [Unreleased]`: its entries would be skipped, so prepare stops on main."""
    r = make_repo(tmp_path)
    log = r.root / "apps/macos/CHANGELOG.md"
    log.write_text("# Changelog\n\n## [Unreleased]\n\n### Fixed\n- an old-style entry\n", encoding="utf-8")
    _fragments(r, {})
    head = _git(r.root, "rev-parse", "HEAD")
    done = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode != 0
    assert "apps/macos/CHANGELOG.md: has a '## [Unreleased]' heading" in done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "main" and _git(r.root, "rev-parse", "HEAD") == head
    assert _git(r.root, "branch", "--list", "release/*") == ""


def test_prepare_refuses_a_malformed_fragment_before_branching(tmp_path):
    r = make_repo(tmp_path)
    _fragments(r, {"plugin/changelog.d/ok.fixed.md": "- fine\n", "apps/macos/changelog.d/bad.fixes.md": "- x\n"})
    head = _git(r.root, "rev-parse", "HEAD")
    done = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode != 0
    assert "bad.fixes.md: unknown section 'fixes'" in done.stderr and "the changelog check failed" in done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "main" and _git(r.root, "rev-parse", "HEAD") == head
    assert _git(r.root, "branch", "--list", "release/*") == "" and _git(r.root, "status", "--porcelain") == ""
    assert (r.root / "plugin/changelog.d/ok.fixed.md").exists()


def test_an_rc_does_not_consume_fragments(tmp_path):
    """prepare consumed main's fragments; one added on the release branch afterwards stays a fragment."""
    r = make_repo(tmp_path)
    _fragments(r, {"plugin/changelog.d/before.fixed.md": "- in the release\n"})
    assert r.run("prepare", "0.15.0").returncode == 0  # leaves HEAD on release/v0.15.0, pushed
    _fragments(r, {"plugin/changelog.d/after.fixed.md": "- after prepare\n"}, branch="release/v0.15.0")
    changelogs = {rel: (r.root / rel).read_text(encoding="utf-8") for rel in versioning._CHANGELOGS}
    done = r.run("rc", "v0.15.0-rc.1", extra_env={"SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert (r.root / "plugin/changelog.d/after.fixed.md").exists()
    assert {rel: (r.root / rel).read_text(encoding="utf-8") for rel in versioning._CHANGELOGS} == changelogs
    assert _git(r.root, "status", "--porcelain") == ""
    notes = (r.root / ".release/v0.15.0-rc.1/release-notes.md").read_text(encoding="utf-8")
    assert "- in the release" in notes and "after prepare" not in notes


def test_prepare_dry_run_pushes_nothing_and_opens_no_pr(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", "patch", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert not any(c.startswith("gh ") for c in r.calls())
    assert _git(r.origin, "branch", "--list", "release/*") == ""
    notes = r.root / ".release" / "notes-v0.14.1.md"
    assert str(notes) in done.stdout and "an app thing" in notes.read_text(encoding="utf-8")
    assert _git(r.root, "status", "--porcelain") == ""  # .release/ is ignored


def test_prepare_pushes_the_branch_and_opens_the_pr(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", "patch")
    assert done.returncode == 0, done.stderr
    assert "release/v0.14.1" in _git(r.origin, "branch", "--list", "release/*")
    pr = [c for c in r.calls() if c.startswith("gh pr create")]
    assert len(pr) == 1 and "--repo Raven-Scout/Scout" in pr[0] and "--title release: v0.14.1" in pr[0]
    assert " --body " not in pr[0]
    body = Path(_arg_after(pr[0], "--body-file")).read_text(encoding="utf-8")
    assert body.startswith("Release prep for Scout v0.14.1. Once the four required checks pass, merge it with ")
    assert "**Create a merge commit** (not squash)" in body and "`scripts/release.sh finalize v0.14.1`" in body
    notes = body.split("\n---\n", 1)[1]
    assert "## App" in notes and "an app thing" in notes and "## Plugin and engine" in notes
    assert "compare/plugin/v0.14.0...v0.14.1" in notes  # --prev from previous-release


def _touch_phases(r, msg="feat: a phase rule changes"):
    rule = r.root / "plugin/phases/core/rule.md"
    rule.parent.mkdir(parents=True, exist_ok=True)
    rule.write_text(msg + "\n", encoding="utf-8")
    _git(r.root, "add", "-A")
    _git(r.root, "commit", "-q", "-m", msg)
    _git(r.root, "push", "-q", "origin", "main")


def _eval_result(r, stamp):
    """A local eval result dir as `eval.sh run` names it: <scenario>-<arm>-<YYYYMMDD-HHMMSS>-<rep>."""
    d = r.root / ".eval-results" / f"busy-weekday-head-{stamp}-1"
    d.mkdir(parents=True)
    (d / "meta.json").write_text("{}", encoding="utf-8")


def test_prepare_reminds_to_run_the_eval_when_no_local_result_exists(tmp_path):
    r = make_repo(tmp_path)
    _touch_phases(r)
    done = r.run("prepare", "patch", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert "Eval (a local step, not a gate): no local eval result yet" in done.stdout
    assert "plugin/scripts/eval.sh compare <scenarios> --base plugin/v0.14.0" in done.stdout  # phases/ changed


def test_prepare_says_phases_changed_since_the_newest_eval_result(tmp_path):
    r = make_repo(tmp_path)
    _eval_result(r, "20200101-000000")
    _eval_result(r, "20200102-093000")
    _touch_phases(r)
    done = r.run("prepare", "patch", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert "newest local eval result 2020-01-02 09:30; plugin/phases changed since it (1 commit)" in done.stdout


def test_prepare_says_phases_unchanged_and_suggests_a_plain_run(tmp_path):
    r = make_repo(tmp_path)
    _eval_result(r, "20990101-000000")
    done = r.run("prepare", "patch", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert "newest local eval result 2099-01-01 00:00; plugin/phases unchanged since it" in done.stdout
    assert "plugin/scripts/eval.sh run <scenarios>" in done.stdout and "compare" not in done.stdout


def test_the_eval_reminder_never_stops_a_release(tmp_path):
    r = make_repo(tmp_path)
    (r.root / ".eval-results" / "not-a-result-dir").mkdir(parents=True)
    (r.root / ".eval-results" / "busy-weekday-head-2026x-1").mkdir()
    done = r.run("prepare", "patch")
    assert done.returncode == 0, done.stderr
    assert "no local eval result yet" in done.stdout
    pr = [c for c in r.calls() if c.startswith("gh pr create")]
    body = Path(_arg_after(pr[0], "--body-file")).read_text(encoding="utf-8")
    assert "- [ ] Eval (local, not a gate): ran `plugin/scripts/eval.sh` on my own Claude login" in body


def _kb_gate_result(r, stamp, verdict):
    """A kb-gate result dir as `eval.sh kb-gate` leaves it: its report beside the sample."""
    d = r.root / ".eval-results" / f"kb-front-page-kb-gate-{stamp}-1"
    d.mkdir(parents=True)
    checkout = {"commit": "ab12cd34ef56" * 3 + "abcd", "branch": "main", "dirty": False}
    report = {"gate": "kb-writing", "verdict": verdict, "passed": verdict == "pass", "sample": {"checkout": checkout}}
    (d / "kb-gate-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def test_prepare_names_the_kb_writing_gate_and_the_release_pr_carries_it(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", "patch")
    assert done.returncode == 0, done.stderr  # a reminder: the gate needs a Claude login, so it never refuses
    assert "→ KB-writing gate (a release gate, run locally): no local result yet." in done.stdout
    assert "    plugin/scripts/eval.sh kb-gate" in done.stdout
    pr = [c for c in r.calls() if c.startswith("gh pr create")]
    body = Path(_arg_after(pr[0], "--body-file")).read_text(encoding="utf-8")
    assert "- [ ] KB-writing gate (local, **a release gate**): `plugin/scripts/eval.sh kb-gate` passed (exit 0)" in body
    assert body.index("KB-writing gate") < body.index("Eval (local, not a gate)")


def test_prepare_reports_the_newest_kb_gate_verdict(tmp_path):
    r = make_repo(tmp_path)
    _kb_gate_result(r, "20200101-000000", "pass")
    _kb_gate_result(r, "20200102-093000", "fail")
    done = r.run("prepare", "patch", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    newest = "KB-writing gate (a release gate, run locally): newest local result 2020-01-02 09:30, fail,"
    assert f"{newest} on main @ {'ab12cd34ef56' * 3}abcd." in done.stdout
    # It can't be this release's run, and says so: prepare made the release commit just before.
    assert "That is NOT a run of this release" in done.stdout
    assert "On release/v0.14.1, before merging the release PR" in done.stdout


def test_prepare_names_the_headless_self_update_rehearsal(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", "patch")
    assert done.returncode == 0, done.stderr
    branch = next(c for c in r.calls() if c.startswith("gh pr create")).split("--head ")[1].split()[0]
    line = f"scripts/e2e/self-update/run.sh --from plugin/v0.14.0 --to {branch}"
    assert "→ Headless self-update rehearsal (not a gate)" in done.stdout and line in done.stdout
    pr = [c for c in r.calls() if c.startswith("gh pr create")]
    body = Path(_arg_after(pr[0], "--body-file")).read_text(encoding="utf-8")
    assert "- [ ] Headless self-update rehearsal (not a gate): this PR's `e2e` check" in body
    assert f"by hand: `{line}`) passed, or I said why not." in body


def test_prepare_refuses_an_existing_release_branch(tmp_path):
    r = make_repo(tmp_path)
    head = _git(r.root, "rev-parse", "HEAD")
    msg = "release/v0.15.0 already exists (locally or on origin). Delete it or finish that release first."
    _git(r.root, "branch", "release/v0.15.0")  # a rerun after a prepare that died after `checkout -b`
    local = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert local.returncode != 0 and msg in local.stderr
    _git(r.root, "push", "-q", "origin", "release/v0.15.0")
    _git(r.root, "branch", "-q", "-D", "release/v0.15.0")
    remote = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert remote.returncode != 0 and msg in remote.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "main" and _git(r.root, "rev-parse", "HEAD") == head
    assert _git(r.root, "branch", "--list", "release/*") == "" and _git(r.root, "status", "--porcelain") == ""
    assert r.calls() == []


def test_prepare_refuses_a_version_not_above_the_current_one(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("prepare", "0.14.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode != 0 and "0.14.0 is not above the current version 0.14.0" in done.stderr
    assert "Traceback" not in done.stderr and _git(r.root, "branch", "--list", "release/*") == ""


def test_prepare_refuses_a_version_already_in_a_changelog(tmp_path):
    r = make_repo(tmp_path)
    log = r.root / "apps/macos/CHANGELOG.md"
    log.write_text(log.read_text(encoding="utf-8") + "\n## [0.15.0] - 2026-01-01\n- stray\n", encoding="utf-8")
    _git(r.root, "commit", "-q", "-am", "docs: a stray section")
    _git(r.root, "push", "-q", "origin", "main")
    done = r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode != 0 and "apps/macos/CHANGELOG.md already has a [0.15.0] section" in done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(r.root, "branch", "--list", "release/*") == ""


def test_no_python_dies_with_the_dev_venv_command(tmp_path):
    r = make_repo(tmp_path)
    assert not (r.root / "plugin/engine/.venv").exists() and not (r.root / "plugin/.venv").exists()
    done = r.run("prepare", extra_env={"SCOUT_PY": ""})
    assert done.returncode != 0
    assert (
        f"{r.root}/plugin/engine/.venv/bin/python" in done.stderr and f"{r.root}/plugin/.venv/bin/python" in done.stderr
    )
    assert _DEV_VENV in done.stderr and "install-venv.sh" not in done.stderr
    assert r.calls() == []


def test_prepare_lint_needs_the_dev_venv_tools_and_runs_before_the_branch(tmp_path):
    r = make_repo(tmp_path)
    bare = tmp_path / "bare-python" / "bin"  # a Python with no ruff or mypy beside it
    bare.mkdir(parents=True)
    (bare / "python").symlink_to(sys.executable)
    env = {"SCOUT_PY": str(bare / "python"), "SCOUT_RELEASE_SKIP_LINT": "0", "SKIP_RELEASE": "1"}
    done = r.run("prepare", "patch", extra_env=env)
    assert done.returncode != 0 and f"{bare}/ruff" in done.stderr and _DEV_VENV in done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert _git(r.root, "branch", "--list", "release/*") == "" and _git(r.root, "status", "--porcelain") == ""


def test_prepare_refuses_a_dirty_tree(tmp_path):
    r = make_repo(tmp_path)
    (r.root / "stray.txt").write_text("x")
    done = r.run("prepare")
    assert done.returncode != 0 and "not clean" in done.stderr


def test_prepare_refuses_off_main_and_out_of_sync(tmp_path):
    r = make_repo(tmp_path)
    _git(r.root, "switch", "-q", "-c", "other")
    assert "run from main" in r.run("prepare").stderr
    _git(r.root, "switch", "-q", "main")
    _git(r.root, "commit", "-q", "--allow-empty", "-m", "chore: local only")
    assert "not in sync" in r.run("prepare").stderr


def test_refuses_a_clone_of_another_repo(tmp_path):
    claimed = "https://github.com/Raven-Scout/scout-app-legacy.git"
    r = make_repo(tmp_path, origin_url=claimed)
    # The slug check reads the raw claim; anything that fetches gets a local path instead of GitHub.
    assert _git(r.root, "config", "--get", "remote.origin.url") == claimed
    assert _git(r.root, "ls-remote", "--get-url", "origin") == f"{r.origin}Raven-Scout/scout-app-legacy.git"
    for args in (("prepare",), ("finalize", "v0.15.0"), ("rc", "v0.15.1-rc.1")):
        done = r.run(*args)
        assert done.returncode != 0 and "not Raven-Scout/Scout" in done.stderr, args
    assert r.calls() == []


def _merge_release(r, version="0.15.0"):
    """Simulate prepare + a merged release PR: bump on main and push it."""
    assert r.run("prepare", version, extra_env={"SKIP_RELEASE": "1"}).returncode == 0
    _git(r.root, "switch", "-q", "main")
    _git(r.root, "merge", "-q", "--ff-only", f"release/v{version}")
    _git(r.root, "push", "-q", "origin", "main")
    return _git(r.root, "rev-parse", "HEAD")


@pytest.mark.parametrize("keychain", ["", "/Users/alex/Library/Keychains/login.keychain-db"])
def test_notarization_uses_the_configured_keychain(tmp_path, keychain):
    """SCOUT_NOTARY_KEYCHAIN points notarytool at a file-based keychain, which stays
    readable while the screen is locked; unset, notarytool searches the default keychains."""
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"SCOUT_NOTARY_KEYCHAIN": keychain})
    assert done.returncode == 0, done.stderr
    submits = [c for c in r.calls() if c.startswith("xcrun notarytool submit")]
    assert len(submits) == 2
    for call in submits:
        assert "--keychain-profile scout-notary" in call
        assert (f"--keychain {keychain}" in call) if keychain else (" --keychain " not in call)


def test_finalize_publishes_once_after_notarization(tmp_path):
    r = make_repo(tmp_path)
    sha = _merge_release(r)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    calls = r.calls()
    publish = [i for i, c in enumerate(calls) if c.startswith("gh release create")]
    notarize = [i for i, c in enumerate(calls) if c.startswith("xcrun notarytool submit")]
    assert len(publish) == 1 and len(notarize) == 2 and max(notarize) < publish[0]
    line = calls[publish[0]]
    assert f"--target {sha}" in line and " --latest " in f"{line} " and "--prerelease" not in line
    assert "Scout-0.15.0.dmg" in line and "appcast.xml" not in line
    assert any(w.endswith("/Scout.dmg") for w in line.split())  # the website's stable download name
    assert "MARKETING_VERSION=0.15.0" in next(c for c in calls if c.startswith("xcodebuild"))
    assert f"CURRENT_PROJECT_VERSION={_git(r.root, 'rev-list', '--count', sha)}" in next(
        c for c in calls if c.startswith("xcodebuild")
    )
    assert _git(r.root, "ls-remote", "--tags", "origin", "v0.15.0") == ""  # gh (stubbed) owns tag creation
    assert not (r.root / ".release" / "v0.15.0").exists()


def test_finalize_builds_the_release_commit_not_what_merged_after_it(tmp_path):
    r = make_repo(tmp_path)
    release = _merge_release(r)
    _git(r.root, "commit", "-q", "--allow-empty", "-m", "feat: merged after the release PR")
    _git(r.root, "push", "-q", "origin", "main")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    assert "note: 1 commit(s) on origin/main after the release commit are not in v0.15.0" in done.stdout
    calls = r.calls()
    assert f"--target {release}" in next(c for c in calls if c.startswith("gh release create"))
    count = _git(r.root, "rev-list", "--count", release)
    assert f"CURRENT_PROJECT_VERSION={count}" in next(c for c in calls if c.startswith("xcodebuild"))


def _stable(r) -> str:
    """origin's `stable`: what marketplace installs and `claude plugin update` read (#362). '' when absent."""
    out = _git(r.origin, "for-each-ref", "--format=%(objectname)", "refs/heads/stable")
    return out


def test_finalize_moves_stable_to_the_release_commit_not_mains_tip(tmp_path):
    r = make_repo(tmp_path)
    release = _merge_release(r)
    _git(r.root, "commit", "-q", "--allow-empty", "-m", "feat: merged after the release PR")
    _git(r.root, "push", "-q", "origin", "main")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    assert _stable(r) == release
    assert "✓ stable → " in done.stdout


def test_finalize_creates_stable_when_origin_has_none(tmp_path):
    r = make_repo(tmp_path)
    _git(r.root, "push", "-q", "origin", ":refs/heads/stable")
    release = _merge_release(r)
    assert r.run("finalize", "v0.15.0").returncode == 0
    assert _stable(r) == release


def test_stable_moves_only_after_publishing(tmp_path):
    r = make_repo(tmp_path)
    before = _stable(r)
    _merge_release(r)
    assert r.run("finalize", "v0.15.0", extra_env={"FAKE_GH_EXIT": "1"}).returncode != 0
    assert _stable(r) == before
    assert r.run("finalize", "v0.15.0", extra_env={"FAKE_NOTARY_EXIT": "1"}).returncode != 0
    assert _stable(r) == before
    assert r.run("finalize", "v0.15.0", extra_env={"SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"}).returncode == 0
    assert _stable(r) == before


def test_rc_never_moves_stable(tmp_path):
    r = make_repo(tmp_path)
    before = _stable(r)
    assert r.run("prepare", "0.15.0").returncode == 0
    assert r.run("rc", "v0.15.0-rc.1").returncode == 0
    assert _stable(r) == before


def test_finalize_refuses_before_building_when_stable_cannot_fast_forward(tmp_path):
    r = make_repo(tmp_path)
    _git(r.root, "switch", "-q", "-c", "elsewhere", "plugin/v0.14.0")
    _git(r.root, "commit", "-q", "--allow-empty", "-m", "not on main")
    _git(r.root, "push", "-q", "-f", "origin", "HEAD:refs/heads/stable")
    _git(r.root, "switch", "-q", "main")
    _merge_release(r)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0
    assert "origin's stable" in done.stderr and "is not an ancestor of" in done.stderr
    assert not any(c.startswith(("xcodebuild", "gh release")) for c in r.calls())


def test_a_rejected_stable_push_says_the_release_is_live_and_how_to_finish(tmp_path):
    r = make_repo(tmp_path)
    release = _merge_release(r)
    hook = r.origin / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 'stable is locked' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0
    assert "✓ Published v0.15.0" in done.stdout
    assert f"git push origin {release}:refs/heads/stable" in done.stderr
    assert "the release is live" in done.stderr


def test_an_already_published_tag_says_how_to_finish_moving_stable(tmp_path):
    """gh can fail after the release went live; the re-run then stops here and must still say how to move stable."""
    r = make_repo(tmp_path)
    _merge_release(r)
    _git(r.root, "tag", "v0.15.0")
    _git(r.root, "push", "-q", "origin", "v0.15.0")
    _git(r.root, "tag", "-d", "v0.15.0")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0 and "already exists" in done.stderr
    assert "git push origin v0.15.0^{commit}:refs/heads/stable" in done.stderr


def test_release_script_moves_the_branch_the_marketplace_pins():
    """marketplace.json's git-subdir `ref` and release.sh's STABLE_BRANCH must name the same branch."""
    import json

    entry = json.loads((REAL_REPO / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))["plugins"][0]
    assert entry["source"] == {
        "source": "git-subdir",
        "url": "https://github.com/Raven-Scout/Scout.git",
        "path": "plugin",
        "ref": "stable",
    }
    script = (REAL_REPO / "scripts/release.sh").read_text(encoding="utf-8")
    assert re.search(r'(?m)^STABLE_BRANCH="stable"$', script)


def test_the_plugin_subtree_is_its_own_marketplace_root():
    """plugin/README.md: Agnes serves no files for a git-subdir source, so it reads plugin/ as a marketplace
    root, whose "./" source is the plugin itself. It is the root manifest with only scout, sourced "./" —
    byte for byte what apps/macos/scripts/bundle-engine.sh would generate."""
    import json

    root = json.loads((REAL_REPO / ".claude-plugin/marketplace.json").read_text(encoding="utf-8"))
    own_text = (REAL_REPO / "plugin/.claude-plugin/marketplace.json").read_text(encoding="utf-8")
    scout = [dict(p, source="./") for p in root["plugins"] if p["name"] == "scout"]
    expected = {k: (scout if k == "plugins" else v) for k, v in root.items()}
    assert json.loads(own_text) == expected
    assert own_text == json.dumps(expected, indent=2) + "\n"
    assert (REAL_REPO / "plugin" / ".claude-plugin" / "plugin.json").is_file()


def test_finalize_targets_the_release_pr_merge_commit(tmp_path):
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"}).returncode == 0
    _git(r.root, "switch", "-q", "main")
    merge_msg = "Merge pull request #12 from Raven-Scout/release/v0.15.0"
    _git(r.root, "merge", "-q", "--no-ff", "-m", merge_msg, "release/v0.15.0")
    _git(r.root, "push", "-q", "origin", "main")
    merge = _git(r.root, "rev-parse", "HEAD")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    assert f"--target {merge}" in next(c for c in r.calls() if c.startswith("gh release create"))
    assert "note:" not in done.stdout


def test_finalize_finds_a_squash_merged_release_commit(tmp_path):
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"}).returncode == 0
    _git(r.root, "switch", "-q", "main")
    _git(r.root, "merge", "-q", "--squash", "release/v0.15.0")
    _git(r.root, "commit", "-q", "-m", "release: v0.15.0 (#12)")
    _git(r.root, "push", "-q", "origin", "main")
    squash = _git(r.root, "rev-parse", "HEAD")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    assert f"--target {squash}" in next(c for c in r.calls() if c.startswith("gh release create"))


def test_latest_mismatch_after_publishing_says_the_release_is_live(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"FAKE_LATEST": "v0.14.9"})
    assert done.returncode != 0
    assert "✓ Published v0.15.0" in done.stdout
    assert "published v0.15.0, but /releases/latest is v0.14.9; fix it on GitHub (the release is live)" in done.stderr


def test_finalize_attaches_the_appcast_when_present(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    assert r.run("finalize", "v0.15.0", extra_env={"FAKE_APPCAST": "1"}).returncode == 0
    line = next(c for c in r.calls() if c.startswith("gh release create"))
    assert "appcast.xml" in line
    assert any(w.endswith("/Scout.dmg") for w in line.split())


def test_the_stable_dmg_is_a_copy_never_signed_or_notarized_again(tmp_path):
    """Scout.dmg is a plain copy of the DMG that was signed, notarized and stapled: nothing touches it again."""
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    calls = r.calls()
    assert sum(c.startswith("gh release create") for c in calls) == 1
    touched = [c for c in calls if c.split()[0] in ("codesign", "xcrun", "spctl", "hdiutil")]
    assert not any(w.endswith("/Scout.dmg") for c in touched for w in c.split())


def test_finalize_attaches_the_install_manifest(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    assert r.run("finalize", "v0.15.0").returncode == 0
    assert "scout-release.json" in next(c for c in r.calls() if c.startswith("gh release create"))
    manifest = json.loads(Path(f"{r.log}.manifest").read_text())
    assert manifest == {"name": "scout", "version": "0.15.0", "tag": "v0.15.0"}


def test_an_rc_manifest_names_the_rc_tag_and_the_version_it_carries(tmp_path):
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0").returncode == 0
    assert r.run("rc", "v0.15.0-rc.1").returncode == 0
    manifest = json.loads(Path(f"{r.log}.manifest").read_text())
    assert manifest == {"name": "scout", "version": "0.15.0", "tag": "v0.15.0-rc.1"}
    # A prerelease never becomes /releases/latest, so an rc's manifest can't answer an installer.
    create = next(c for c in r.calls() if c.startswith("gh release create"))
    assert "scout-release.json" in create
    assert "--prerelease" in create and "--latest=false" in create


def test_a_dry_run_builds_the_install_manifest_and_publishes_nothing(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert not [c for c in r.calls() if c.startswith("gh release create")]
    built = r.root / ".release" / "v0.15.0" / "apps" / "macos" / "build" / "release" / "scout-release.json"
    assert json.loads(built.read_text()) == {"name": "scout", "version": "0.15.0", "tag": "v0.15.0"}


def test_refuses_before_the_release_pr_merged(tmp_path):
    r = make_repo(tmp_path)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0 and "Merge the release PR first" in done.stderr
    assert not any(c.startswith(("xcodebuild", "gh release")) for c in r.calls())


def test_refuses_an_existing_tag(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    _git(r.root, "tag", "v0.15.0")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0 and "already exists" in done.stderr


def test_rejected_notarization_publishes_nothing(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"FAKE_NOTARY_EXIT": "1"})
    assert done.returncode != 0
    calls = r.calls()
    assert not any(c.startswith("gh release create") for c in calls)
    assert calls[-1].startswith("xcrun notarytool submit")  # died for the right reason, not some later step


def test_rerun_after_failure_replaces_the_stale_worktree(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    assert r.run("finalize", "v0.15.0", extra_env={"FAKE_GH_EXIT": "1"}).returncode != 0
    assert (r.root / ".release" / "v0.15.0").exists()
    assert r.run("finalize", "v0.15.0").returncode == 0
    assert sum(c.startswith("gh release create") for c in r.calls()) == 2


def test_skip_flags(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert not any(c.startswith(("xcrun", "spctl", "gh release")) for c in r.calls())


def test_skip_notarize_without_skip_release_is_refused(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"SKIP_NOTARIZE": "1"})
    assert done.returncode != 0 and "SKIP_NOTARIZE=1 would publish" in done.stderr
    assert not any(c.startswith("xcodebuild") for c in r.calls())


def test_xcodebuild_failure_is_fatal_with_the_log_tailed(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"FAKE_XCODEBUILD_EXIT": "65"})
    assert done.returncode != 0
    assert "fake compile failure" in done.stderr and "xcodebuild failed" in done.stderr
    assert not any(c.startswith("gh release create") for c in r.calls())
    # The notes render before the build, at the worktree root, so a notes failure costs no build.
    assert "## App" in (r.root / ".release/v0.15.0/release-notes.md").read_text(encoding="utf-8")


def test_bundled_engine_must_match_and_exist(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    wrong = r.run("finalize", "v0.15.0", extra_env={"FAKE_ENGINE_VERSION": "0.14.0"})
    assert wrong.returncode != 0 and "bundled engine is 0.14.0" in wrong.stderr
    missing = r.run("finalize", "v0.15.0", extra_env={"FAKE_NO_ENGINE": "1"})
    assert missing.returncode != 0 and "no bundled engine" in missing.stderr
    dry = r.run("finalize", "v0.15.0", extra_env={"FAKE_NO_ENGINE": "1", "SKIP_RELEASE": "1"})
    assert dry.returncode == 0 and "no bundled engine" in dry.stdout
    assert not any(c.startswith("gh release create") for c in r.calls())


def _add_engine_bundler(r):
    """Ship Part C's bundler in the commits built from here on (its content is never run: xcodebuild is a stub)."""
    bundler = r.root / "apps/macos/scripts/bundle-engine.sh"
    bundler.parent.mkdir(parents=True, exist_ok=True)
    bundler.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    bundler.chmod(0o755)
    _git(r.root, "add", "apps/macos/scripts/bundle-engine.sh")
    _git(r.root, "commit", "-q", "-m", "build(app): bundle the engine")
    _git(r.root, "push", "-q", "origin", "main")


def test_with_the_bundler_a_missing_engine_is_fatal_for_rcs_and_dry_runs_too(tmp_path):
    r = make_repo(tmp_path)
    _add_engine_bundler(r)
    assert r.run("prepare", "0.15.0").returncode == 0  # leaves HEAD on release/v0.15.0, pushed, carrying 0.15.0
    no_engine = {"FAKE_NO_ENGINE": "1"}
    rc = r.run("rc", "v0.15.0-rc.1", extra_env=no_engine)
    assert rc.returncode != 0 and "although this commit ships apps/macos/scripts/bundle-engine.sh" in rc.stderr
    dry = r.run("rc", "v0.15.0-rc.1", extra_env={**no_engine, "SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"})
    assert dry.returncode != 0 and "although this commit ships" in dry.stderr
    wrong = r.run("rc", "v0.15.0-rc.1", extra_env={"FAKE_ENGINE_VERSION": "0.14.0"})
    assert wrong.returncode != 0 and "bundled engine is 0.14.0, the app is 0.15.0" in wrong.stderr
    assert not any(c.startswith(("codesign", "gh release create")) for c in r.calls())
    ok = r.run("rc", "v0.15.0-rc.1")
    assert ok.returncode == 0, ok.stderr


def test_with_the_bundler_a_missing_engine_is_fatal_for_a_dry_run_finalize(tmp_path):
    r = make_repo(tmp_path)
    _add_engine_bundler(r)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"FAKE_NO_ENGINE": "1", "SKIP_RELEASE": "1"})
    assert done.returncode != 0 and "although this commit ships" in done.stderr


def test_without_the_bundler_an_rc_may_skip_the_engine(tmp_path):
    r = make_repo(tmp_path)  # an older commit: no apps/macos/scripts/bundle-engine.sh
    assert r.run("prepare", "0.15.0").returncode == 0
    done = r.run("rc", "v0.15.0-rc.1", extra_env={"FAKE_NO_ENGINE": "1"})
    assert done.returncode == 0, done.stderr
    assert "no bundled engine" in done.stdout


def test_rc_is_a_prerelease_never_latest(tmp_path):
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0").returncode == 0  # leaves HEAD on release/v0.15.0, pushed, carrying 0.15.0
    sha = _git(r.root, "rev-parse", "HEAD")
    done = r.run("rc", "v0.15.0-rc.1")
    assert done.returncode == 0, done.stderr
    line = next(c for c in r.calls() if c.startswith("gh release create"))
    assert "--prerelease" in line and "--latest=false" in line and f"--target {sha}" in line
    assert "Scout-0.15.0-rc.1.dmg" in line and " --latest " not in f"{line} "
    assert not any(w.endswith("/Scout.dmg") for w in line.split())  # an rc isn't Latest; no stable name


def test_dry_run_rc_on_the_local_release_branch(tmp_path):
    """Spec §6's dry-run bar: prepare and rc entirely locally. Nothing is pushed, so nothing can be published."""
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0", extra_env={"SKIP_RELEASE": "1"}).returncode == 0
    done = r.run("rc", "v0.15.0-rc.1", extra_env={"SKIP_NOTARIZE": "1", "SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert any(c.startswith("xcodebuild") for c in r.calls())
    assert not any(c.startswith(("gh ", "xcrun")) for c in r.calls())
    assert _git(r.origin, "branch", "--list", "release/*") == ""
    real = r.run("rc", "v0.15.0-rc.1")  # a real rc still needs the commit pushed
    assert real.returncode != 0 and "is not on any pushed branch" in real.stderr


def test_rc_refuses_a_commit_that_does_not_carry_its_version(tmp_path):
    r = make_repo(tmp_path)  # fresh main, still 0.14.0 — no prepare has run
    done = r.run("rc", "v0.15.0-rc.1")
    assert done.returncode != 0
    assert "Cut release candidates from release/v0.15.0" in done.stderr
    assert not any(c.startswith(("xcodebuild", "gh release")) for c in r.calls())


def test_rc_and_finalize_validate_tag_shapes(tmp_path):
    r = make_repo(tmp_path)
    assert "finalize needs vX.Y.Z" in r.run("finalize", "0.15.0").stderr
    assert "use 'rc'" in r.run("finalize", "v0.15.1-rc.1").stderr
    assert "rc needs vX.Y.Z-rc.N" in r.run("rc", "v0.15.1").stderr


def test_finalize_rejects_tag_glob_over_acceptance(tmp_path):
    r = make_repo(tmp_path)
    for bad in ("v1.2.3foo", "v1.2.3.4", "v01.2.3", "v0.15.0/../../x"):
        done = r.run("finalize", bad)
        assert done.returncode != 0 and "finalize needs vX.Y.Z" in done.stderr, bad
        assert r.calls() == [], bad


def test_rc_rejects_tag_glob_over_acceptance(tmp_path):
    r = make_repo(tmp_path)
    for bad in (
        "v0.15.0-rc.1foo",
        "v0.15.0-rc.2,",
        "v0.15.0.1-rc.1",
        "v0.15.0-beta-rc.1",
        "v0.15.0-rc.0",
    ):
        done = r.run("rc", bad)
        assert done.returncode != 0 and "rc needs vX.Y.Z-rc.N" in done.stderr, bad
        assert r.calls() == [], bad


_HOOK = """#!/bin/bash
case "$1" in
  preflight) echo "sparkle-release.sh $* SPARKLE_BIN=$SPARKLE_BIN" >> "$FAKE_LOG" ;;
  *) echo "sparkle-release.sh $*" >> "$FAKE_LOG" ;;
esac
case "$1" in appcast) [ -n "${FAKE_HOOK_NO_APPCAST:-}" ] || echo '<rss/>' > "$6" ;; esac
exit 0
"""


def _add_sparkle_hook(r, mode=0o755):
    hook = r.root / "apps/macos/scripts/sparkle-release.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(_HOOK, encoding="utf-8")
    hook.chmod(mode)
    _git(r.root, "add", "apps/macos/scripts/sparkle-release.sh")
    _git(r.root, "commit", "-q", "-m", "feat(app): sparkle release hook")
    _git(r.root, "push", "-q", "origin", "main")


def test_sparkle_hook_signs_inside_out_and_writes_the_appcast(tmp_path):
    r = make_repo(tmp_path)
    _add_sparkle_hook(r)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    calls = r.calls()
    idx = {
        k: next(i for i, c in enumerate(calls) if c.startswith(k))
        for k in (
            "xcodebuild",
            "sparkle-release.sh preflight",
            "sparkle-release.sh sign",
            "sparkle-release.sh appcast",
            "gh release create",
        )
    }
    assert idx["xcodebuild"] < idx["sparkle-release.sh preflight"] < idx["sparkle-release.sh sign"]
    assert not any(c.startswith("codesign --force --options runtime") for c in calls)  # the hook signs the app
    last_dmg_notary = max(i for i, c in enumerate(calls) if c.startswith("xcrun stapler staple") and c.endswith(".dmg"))
    assert last_dmg_notary < idx["sparkle-release.sh appcast"] < idx["gh release create"]
    assert "appcast.xml" in calls[idx["gh release create"]]
    appcast = calls[idx["sparkle-release.sh appcast"]].split()
    assert appcast[2].endswith("Scout-0.15.0.dmg") and appcast[3:5] == ["v0.15.0", "Raven-Scout/Scout"]
    assert appcast[5].endswith("/.release/v0.15.0/release-notes.md") and appcast[6].endswith("/appcast.xml")
    # Contract with #318: where the hook finds Sparkle's tools, and the identity it signs with ($* joins it).
    sparkle_bin = calls[idx["sparkle-release.sh preflight"]].split()[-1]
    assert sparkle_bin.startswith("SPARKLE_BIN=/")
    assert sparkle_bin.endswith("/apps/macos/build/SourcePackages/artifacts/sparkle/Sparkle/bin")
    assert calls[idx["sparkle-release.sh sign"]].endswith("/Scout.app Developer ID Application")


def test_finalize_refuses_a_sparkle_hook_that_is_not_executable(tmp_path):
    r = make_repo(tmp_path)
    _add_sparkle_hook(r, mode=0o644)
    sha = _merge_release(r)
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0
    assert (
        f"apps/macos/scripts/sparkle-release.sh exists but is not executable at {sha}; "
        "a release without the hook would ship without appcast.xml"
    ) in done.stderr
    assert not any(c.startswith(("xcodebuild", "codesign", "gh release")) for c in r.calls())


def test_release_without_appcast_is_fatal_when_sparkle_is_present(tmp_path):
    r = make_repo(tmp_path)
    _add_sparkle_hook(r)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env={"FAKE_HOOK_NO_APPCAST": "1"})
    assert done.returncode != 0 and "no appcast.xml" in done.stderr
    assert not any(c.startswith("gh release create") for c in r.calls())


def test_rc_without_appcast_only_warns(tmp_path):
    r = make_repo(tmp_path)
    _add_sparkle_hook(r)
    assert r.run("prepare", "0.15.0").returncode == 0  # leaves HEAD on release/v0.15.0, pushed, carrying 0.15.0
    done = r.run("rc", "v0.15.0-rc.1", extra_env={"FAKE_HOOK_NO_APPCAST": "1"})
    assert done.returncode == 0, done.stderr
    assert "no appcast.xml" in done.stdout
    assert "appcast.xml" not in next(c for c in r.calls() if c.startswith("gh release create"))


def test_finalize_refuses_a_reverted_release(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    _git(r.root, "revert", "--no-edit", "HEAD")
    _git(r.root, "push", "-q", "origin", "main")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode != 0
    assert "origin/main now carries version 0.14.0, not 0.15.0" in done.stderr
    assert not any(c.startswith(("xcodebuild", "gh release")) for c in r.calls())


# The state after plugin/v0.15.0 shipped without the app (2026-10-09): main carries 0.15.0 everywhere, the
# plugin's last release is plugin/v0.15.0, the app's is app/v0.14.0. The first unified release is v0.16.0.
def _split_release_repo(tmp_path):
    return make_repo(tmp_path, version="0.15.0", app_release="0.14.0", after_release="fix: after plugin/v0.15.0")


def test_prepare_after_a_plugin_only_release_proposes_the_next_minor_for_both(tmp_path):
    # Only a fix: since plugin/v0.15.0, but the app's feat: since app/v0.14.0 never shipped, so it's minor.
    r = _split_release_repo(tmp_path)
    done = r.run("prepare", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert "→ minor (feat→minor, else→patch) since plugin/v0.15.0 (app: since app/v0.14.0)" in done.stdout
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "release/v0.16.0"
    assert versioning.assert_in_sync(r.root / "plugin", r.root) == "0.16.0"
    notes = (r.root / ".release" / "notes-v0.16.0.md").read_text(encoding="utf-8")
    compare = "https://github.com/Raven-Scout/Scout/compare"
    assert f"**App changes since app/v0.14.0**: {compare}/app/v0.14.0...v0.16.0" in notes
    assert f"**Plugin and engine changes since plugin/v0.15.0**: {compare}/plugin/v0.15.0...v0.16.0" in notes
    assert "**Full changelog**" not in notes


def test_prepare_after_a_plugin_only_release_counts_no_plugin_commits_before_it(tmp_path):
    # No unshipped app feat:, and only a fix: since plugin/v0.15.0, so it's a patch.
    r = make_repo(tmp_path, version="0.15.0", after_release="fix: after plugin/v0.15.0")
    _git(r.root, "tag", "app/v0.14.0", "plugin/v0.15.0")
    done = r.run("prepare", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode == 0, done.stderr
    assert _git(r.root, "rev-parse", "--abbrev-ref", "HEAD") == "release/v0.15.1"


def test_prepare_refuses_a_version_a_prefixed_tag_already_released(tmp_path):
    r = _split_release_repo(tmp_path)
    _git(r.root, "tag", "plugin/v0.16.0")  # e.g. an urgent patch cut with the old release-plugin.sh
    done = r.run("prepare", "0.16.0", extra_env={"SKIP_RELEASE": "1"})
    assert done.returncode != 0 and "tag plugin/v0.16.0 already exists" in done.stderr
    assert _git(r.root, "branch", "--list", "release/*") == ""


def test_finalize_after_a_plugin_only_release_links_each_artifacts_own_previous_release(tmp_path):
    r = _split_release_repo(tmp_path)
    _merge_release(r, "0.16.0")
    done = r.run("finalize", "v0.16.0", extra_env={"SKIP_RELEASE": "1", "SKIP_NOTARIZE": "1"})
    assert done.returncode == 0, done.stderr
    notes = (r.root / ".release" / "v0.16.0" / "release-notes.md").read_text(encoding="utf-8")
    assert "compare/app/v0.14.0...v0.16.0" in notes and "compare/plugin/v0.15.0...v0.16.0" in notes
    assert "an app thing" in notes and "a plugin thing" in notes


# --- CI gate (#920): finalize and rc publish only a commit CI passed on ---------------------------------


def _ci(r, tmp_path, *results, **env):
    """Point the stub's `gh run list` at RESULTS in turn (the last repeats); returns the env to run with."""
    runs = tmp_path / f"ci-runs-{len(list(tmp_path.glob('ci-runs-*')))}"
    runs.mkdir()
    for i, result in enumerate(results, start=1):
        write_ci(runs, str(i), result)
    write_ci(runs, "last", results[-1])
    return {"FAKE_RUNS_DIR": str(runs), "SCOUT_RELEASE_CI_INTERVAL": "0", **env}


def _built_or_published(r) -> list[str]:
    return [c for c in r.calls() if c.startswith(("security", "xcodebuild", "codesign", "xcrun", "gh release"))]


def test_finalize_checks_ci_on_the_release_commit_before_building(tmp_path):
    r = make_repo(tmp_path)
    sha = _merge_release(r)
    _git(r.root, "commit", "-q", "--allow-empty", "-m", "feat: merged after the release PR")
    _git(r.root, "push", "-q", "origin", "main")
    done = r.run("finalize", "v0.15.0")
    assert done.returncode == 0, done.stderr
    calls = r.calls()
    looks = [i for i, c in enumerate(calls) if c.startswith("gh run list")]
    assert len(looks) == 1 and f"--repo Raven-Scout/Scout --commit {sha} " in calls[looks[0]]
    assert looks[0] < min(calls.index(c) for c in _built_or_published(r))
    assert "every required workflow passed" in done.stdout
    assert "## CI override" not in (tmp_path / "calls.log.notes").read_text(encoding="utf-8")


def test_finalize_refuses_a_release_commit_whose_tests_failed(tmp_path):
    """v0.18.28: published 27 minutes before plugin-test failed on its commit."""
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env=_ci(r, tmp_path, ci_runs(plugin_test="failure")))
    assert done.returncode != 0
    assert "plugin-test (failure)" in done.stderr and "gh run rerun 1001 --failed" in done.stderr
    assert 'scripts/release.sh finalize v0.15.0 --allow-failed-ci "<reason>"' in done.stderr
    assert _built_or_published(r) == []
    assert _stable(r) == _git(r.root, "rev-parse", "plugin/v0.14.0^{commit}")


def test_finalize_publishes_when_only_the_advisory_xcode_27_job_failed(tmp_path):
    """v0.18.33: the release commit's app-ci push run ended `failure` only because its non-blocking Xcode 27
    leg failed. The required app-ci check passed, so finalize publishes without --allow-failed-ci."""
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", extra_env=_ci(r, tmp_path, ci_runs(xcode_27="failure")))
    assert done.returncode == 0, done.stderr
    assert "every required workflow passed" in done.stdout
    assert "not a release gate: ScoutTests (Xcode 27, non-blocking) failure" in done.stdout
    assert any(c.startswith("gh run view 1004 --repo Raven-Scout/Scout --json jobs") for c in r.calls())
    assert "## CI override" not in (tmp_path / "calls.log.notes").read_text(encoding="utf-8")
    assert sum(c.startswith("gh release create") for c in r.calls()) == 1


def test_allow_failed_ci_publishes_and_records_the_reason(tmp_path):
    r = make_repo(tmp_path)
    sha = _merge_release(r)
    reason = "test_cold_start timing flake on the macOS leg\nsee the rerun"
    env = _ci(r, tmp_path, ci_runs(plugin_test="failure"))
    done = r.run("finalize", "v0.15.0", "--allow-failed-ci", reason, extra_env=env)
    assert done.returncode == 0, done.stderr
    assert f"Reason: {reason}" in done.stdout
    notes = (tmp_path / "calls.log.notes").read_text(encoding="utf-8")
    assert f"## CI override\n\nPublished although CI did not pass on `{sha}`" in notes
    assert "> test_cold_start timing flake on the macOS leg\n> see the rerun\n" in notes
    assert "- plugin-test: failure (https://github.com/Raven-Scout/Scout/actions/runs/1001)" in notes
    assert "- app-ci: success" in notes
    assert sum(c.startswith("gh release create") for c in r.calls()) == 1


def test_allow_failed_ci_waits_for_the_other_runs_to_finish(tmp_path):
    """Without the override a failure refuses at once; with it, nothing publishes over a run in progress."""
    r = make_repo(tmp_path)
    _merge_release(r)
    first = ci_runs(plugin_test="failure", app_ci="in_progress")
    env = _ci(r, tmp_path, first, ci_runs(plugin_test="failure"))
    refused = r.run("finalize", "v0.15.0", extra_env=env)
    assert refused.returncode != 0 and sum(c.startswith("gh run list") for c in r.calls()) == 1
    r.log.unlink()
    done = r.run("finalize", "v0.15.0", "--allow-failed-ci=flaky", extra_env=env)
    assert done.returncode == 0, done.stderr
    assert sum(c.startswith("gh run list") for c in r.calls()) == 2 and "waiting for CI" in done.stdout


@pytest.mark.parametrize("args", [("--allow-failed-ci",), ("--allow-failed-ci", ""), ("--allow-failed-ci=  ",)])
def test_allow_failed_ci_needs_a_reason(tmp_path, args):
    r = make_repo(tmp_path)
    _merge_release(r)
    done = r.run("finalize", "v0.15.0", *args)
    assert done.returncode != 0 and "--allow-failed-ci needs a" in done.stderr
    assert r.calls() == []


def test_finalize_refuses_unknown_options_and_a_second_tag(tmp_path):
    r = make_repo(tmp_path)
    assert "unknown option '--force'" in r.run("finalize", "v0.15.0", "--force").stderr
    assert "one tag only" in r.run("finalize", "v0.15.0", "v0.15.1").stderr
    assert r.calls() == []


def test_finalize_waits_while_ci_runs_then_publishes(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(
        r, tmp_path, ci_runs(plugin_test="queued", app_ci="absent"), ci_runs(plugin_test="in_progress"), ci_runs()
    )
    done = r.run("finalize", "v0.15.0", extra_env=env)
    assert done.returncode == 0, done.stderr
    assert "waiting for CI" in done.stdout and "plugin-test queued, app-ci not started" in done.stdout
    assert sum(c.startswith("gh run list") for c in r.calls()) == 3
    assert sum(c.startswith("gh release create") for c in r.calls()) == 1


@pytest.mark.parametrize("override", [(), ("--allow-failed-ci", "flaky")])
def test_ci_still_running_at_the_timeout_refuses_even_with_the_override(tmp_path, override):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(r, tmp_path, ci_runs(app_ci="in_progress"), SCOUT_RELEASE_CI_TIMEOUT="0")
    done = r.run("finalize", "v0.15.0", *override, extra_env=env)
    assert done.returncode != 0 and "CI did not run to the end" in done.stderr
    assert "re-run: scripts/release.sh finalize v0.15.0" in done.stderr
    assert _built_or_published(r) == []


@pytest.mark.parametrize("conclusion", ["cancelled", "startup_failure", "stale", "action_required", "skipped"])
def test_a_run_that_never_ran_to_the_end_refuses_even_with_the_override(tmp_path, conclusion):
    """A merge to main after the release PR cancels the release commit's app-ci run (app-ci's main concurrency
    group cancels in progress): no app test ever ran on that commit, so no reason may publish it."""
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(r, tmp_path, ci_runs(plugin_test="failure", app_ci=conclusion))
    done = r.run("finalize", "v0.15.0", "--allow-failed-ci", "flaky", extra_env=env)
    assert done.returncode != 0 and f"app-ci ({conclusion})" in done.stderr
    assert "gh run rerun 1004 --repo Raven-Scout/Scout" in done.stderr
    assert "CI did not run to the end" in done.stderr and "--allow-failed-ci does not cover that" in done.stderr
    assert "Re-run a cancelled run on that commit" in done.stderr
    assert _built_or_published(r) == []


def test_timed_out_is_a_failure_the_override_may_cover(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(r, tmp_path, ci_runs(plugin_test="timed_out"))
    assert r.run("finalize", "v0.15.0", extra_env=env).returncode != 0
    done = r.run("finalize", "v0.15.0", "--allow-failed-ci", "hung runner", extra_env=env)
    assert done.returncode == 0, done.stderr


def test_finalize_counts_only_push_runs(tmp_path):
    """A newer pull_request run on the same commit (a skipped suite reports success) can't stand in for the
    release commit's own push run."""
    r = make_repo(tmp_path)
    _merge_release(r)
    pr_pass = [{**run, "createdAt": "2026-12-10T13:00:00Z"} for run in ci_runs("pull_request")]
    done = r.run("finalize", "v0.15.0", extra_env=_ci(r, tmp_path, ci_runs(plugin_test="failure") + pr_pass))
    assert done.returncode != 0 and "plugin-test (failure)" in done.stderr
    only_pr = _ci(r, tmp_path, ci_runs("pull_request"), SCOUT_RELEASE_CI_TIMEOUT="0")
    done = r.run("finalize", "v0.15.0", extra_env=only_pr)
    assert done.returncode != 0 and "no push run on" in done.stderr
    assert _built_or_published(r) == []


def test_a_required_workflow_that_never_ran_refuses(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(r, tmp_path, ci_runs(contract="absent"), SCOUT_RELEASE_CI_TIMEOUT="0")
    done = r.run("finalize", "v0.15.0", extra_env=env)
    assert done.returncode != 0 and "no push run on" in done.stderr and "contract" in done.stderr
    assert _built_or_published(r) == []


@pytest.mark.parametrize("override", [(), ("--allow-failed-ci", "flaky")])
def test_finalize_fails_closed_when_github_cannot_be_asked(tmp_path, override):
    """gh signed out or offline: refuse after a few tries, never skip the check, and no override gets past it."""
    r = make_repo(tmp_path)
    _merge_release(r)
    env = {"FAKE_RUN_LIST_EXIT": "1", "SCOUT_RELEASE_CI_INTERVAL": "0"}
    done = r.run("finalize", "v0.15.0", *override, extra_env=env)
    assert done.returncode != 0
    assert "could not check CI" in done.stderr and "error connecting to api.github.com" in done.stderr
    assert sum(c.startswith("gh run list") for c in r.calls()) == 3
    assert _built_or_published(r) == []


def test_one_failed_lookup_does_not_end_the_wait(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = _ci(r, tmp_path, ci_runs(app_ci="in_progress"), ci_runs(), FAKE_RUN_LIST_FAIL_CALLS="2 3")
    done = r.run("finalize", "v0.15.0", extra_env=env)
    assert done.returncode == 0, done.stderr
    assert "could not read the CI runs" in done.stdout and "trying again" in done.stdout
    assert sum(c.startswith("gh run list") for c in r.calls()) == 4


def test_a_dry_run_does_not_ask_github(tmp_path):
    r = make_repo(tmp_path)
    _merge_release(r)
    env = {"SKIP_RELEASE": "1", "SKIP_NOTARIZE": "1", "FAKE_RUN_LIST_EXIT": "1"}
    done = r.run("finalize", "v0.15.0", extra_env=env)
    assert done.returncode == 0, done.stderr
    assert "SKIP_RELEASE=1: not checking CI" in done.stdout
    assert not any(c.startswith("gh ") for c in r.calls())


def test_rc_checks_the_release_prs_runs_on_its_own_commit(tmp_path):
    """An rc is the release PR's head: the PR's pull_request runs are on that exact commit. A push to
    release/* starts none of the required workflows, so push runs don't count for an rc."""
    r = make_repo(tmp_path)
    assert r.run("prepare", "0.15.0").returncode == 0
    sha = _git(r.root, "rev-parse", "HEAD")
    failed = _ci(r, tmp_path, ci_runs("pull_request", app_ci="failure") + ci_runs())
    done = r.run("rc", "v0.15.0-rc.1", extra_env=failed)
    assert done.returncode != 0 and "app-ci (failure)" in done.stderr
    assert 'scripts/release.sh rc v0.15.0-rc.1 --allow-failed-ci "<reason>"' in done.stderr
    assert f"--commit {sha} " in next(c for c in r.calls() if c.startswith("gh run list"))
    assert _built_or_published(r) == []
    only_push = _ci(r, tmp_path, ci_runs(), SCOUT_RELEASE_CI_TIMEOUT="0")
    done = r.run("rc", "v0.15.0-rc.1", extra_env=only_push)
    assert done.returncode != 0 and "no pull_request run on" in done.stderr
    r.log.unlink()
    done = r.run("rc", "v0.15.0-rc.1", "--allow-failed-ci", "known flake", extra_env=failed)
    assert done.returncode == 0, done.stderr
    assert "## CI override" in (tmp_path / "calls.log.notes").read_text(encoding="utf-8")


_RELEASE_PATH = "plugin/.claude-plugin/plugin.json"


def _workflows() -> dict[str, dict]:
    """Each workflow's `on:` by its `name:`, the name `gh run list` reports and REQUIRED_CI uses."""
    import yaml

    found: dict[str, dict] = {}
    for path in sorted((REAL_REPO / ".github" / "workflows").glob("*.yml")):
        wf = yaml.safe_load(path.read_text(encoding="utf-8"))
        # Two workflows with one name would let either's run satisfy the gate for the other.
        assert wf["name"] not in found, f"two workflows are named {wf['name']!r}"
        found[wf["name"]] = {"on": wf.get("on", wf.get(True)), "jobs": wf["jobs"]}  # YAML 1.1: bare `on:` is True
    return found


def _gh_glob(pattern: str) -> re.Pattern[str]:
    """A GitHub Actions path filter as a regex: `**` crosses `/`, `*` doesn't, `?` is one character."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out)


def _last_match(patterns: list[str], path: str) -> bool:
    """GitHub's rule: patterns apply in order, and a later `!pattern` takes a path back out."""
    hit = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        if _gh_glob(pattern[1:] if negated else pattern).fullmatch(path):
            hit = not negated
    return hit


def _push_starts_it(push: dict, path: str) -> bool:
    if "paths" in push and not _last_match(push["paths"], path):
        return False
    return not ("paths-ignore" in push and _last_match(push["paths-ignore"], path))


def test_the_path_filter_reading_follows_githubs_rules():
    assert _push_starts_it({}, _RELEASE_PATH)
    assert _push_starts_it({"paths": ["plugin/**"]}, _RELEASE_PATH)
    assert not _push_starts_it({"paths": ["plugin/*"]}, _RELEASE_PATH)
    assert not _push_starts_it({"paths": ["plugin/**", "!plugin/.claude-plugin/**"]}, _RELEASE_PATH)
    assert _push_starts_it({"paths": ["plugin/**", "!plugin/.claude-plugin/**", _RELEASE_PATH]}, _RELEASE_PATH)
    assert not _push_starts_it({"paths-ignore": ["**/*.json"]}, _RELEASE_PATH)
    assert _push_starts_it({"paths-ignore": ["**/*.json", "!plugin/**"]}, _RELEASE_PATH)


def test_the_required_workflows_exist_and_run_on_every_release_commit():
    """REQUIRED_CI names real workflows, and a release commit's push to main starts each one: it changes
    plugin/.claude-plugin/plugin.json, so each push trigger must run on main for that path. Each must
    also run on pull requests, which is what an rc's commit has."""
    text = (REAL_REPO / "scripts" / "release.sh").read_text(encoding="utf-8")
    m = re.search(r"^REQUIRED_CI=\(([^)]*)\)$", text, re.M)
    assert m and tuple(m.group(1).split()) == REQUIRED_CI
    workflows = _workflows()
    for name in REQUIRED_CI:
        triggers = workflows[name]["on"]
        assert "pull_request" in triggers, name
        push = triggers["push"]
        assert "main" in push["branches"], name
        assert _push_starts_it(push, _RELEASE_PATH), name


def test_each_required_workflow_gates_on_its_aggregate_job_and_only_declared_advisory_jobs_stay_outside():
    """release_ci judges a run by its aggregate job (named like the workflow: the check the merge ruleset
    requires) and every other job but ADVISORY_JOBS. That is only the merge gate if the aggregate needs every
    job but the advisory ones and fails on anything but success or skipped, and if each advisory job really
    sits outside it. A new non-blocking job must be declared in ADVISORY_JOBS, or releases refuse it."""
    from scout.scripts import release_ci

    workflows = _workflows()
    assert set(release_ci.ADVISORY_JOBS) <= set(REQUIRED_CI)
    for name in REQUIRED_CI:
        jobs = workflows[name]["jobs"]
        # The YAML `name:`, not what gh reports: a `${{ }}` or a matrix in an advisory job's name would make
        # gh report another name (`… (macos-26)`) and still pass here. That fails closed: release_ci counts
        # the reported name as an undeclared job, which refuses the release until ADVISORY_JOBS matches it.
        names = {job_id: job.get("name", job_id) for job_id, job in jobs.items()}
        assert len(set(names.values())) == len(names), name  # a job name picks out one job
        (aggregate_id,) = [job_id for job_id, job_name in names.items() if job_name == name]
        aggregate = jobs[aggregate_id]
        needs = aggregate["needs"] if isinstance(aggregate["needs"], list) else [aggregate["needs"]]
        outside = {names[job_id] for job_id in jobs if job_id != aggregate_id and job_id not in needs}
        assert outside == release_ci.ADVISORY_JOBS.get(name, frozenset()), name
        assert all("non-blocking" in job_name for job_name in outside), name
        assert aggregate["if"] == "${{ !cancelled() }}", name
        script = "\n".join(step.get("run", "") for step in aggregate["steps"])
        assert "needs.*.result" in script and "success|skipped) ;;" in script and "exit 1" in script, name


def test_the_xcode_27_leg_is_the_advisory_job_and_runs_on_pushes_only():
    """The case v0.18.33 hit: the leg PR CI never runs, so only this test sees it before a release does."""
    from scout.scripts import release_ci

    jobs = _workflows()["app-ci"]["jobs"]
    assert release_ci.ADVISORY_JOBS["app-ci"] == {jobs["xcode-27"]["name"]}
    assert "github.event_name != 'pull_request'" in jobs["xcode-27"]["if"]
    assert "xcode-27" not in jobs["app-ci"]["needs"]


def _gate_script(tmp_path: Path, script: str, *args: str) -> str:
    out = tmp_path / f"{script}.out"
    out.write_text("", encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "GITHUB_EVENT_NAME": "push", "GITHUB_OUTPUT": str(out)}
    done = subprocess.run(
        ["bash", str(REAL_REPO / ".github" / "scripts" / script), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    return out.read_text(encoding="utf-8").strip()


def test_a_push_run_of_a_required_workflow_runs_its_suites_in_full(tmp_path):
    """The gate trusts a push run's `success` only because a push run tests everything: its `changes` job
    must answer run=true and version_only=false for a push, whatever changed. If version-bump-only.sh ever
    applied to pushes, a release commit's suites would skip and still report success."""
    assert _gate_script(tmp_path, "changed-paths.sh", "^(nothing-matches-this)$") == "run=true"
    assert _gate_script(tmp_path, "version-bump-only.sh") == "version_only=false"
    allowed = (".github/scripts/changed-paths.sh", ".github/scripts/version-bump-only.sh")
    workflows = _workflows()
    for name in REQUIRED_CI:
        changes = workflows[name]["jobs"].get("changes")
        if changes is None:
            continue
        # The `changes` job decides whether the suites run; nothing but these two scripts may decide it. Two
        # other steps of plugin-test's can't: `run` reads neither. The test below holds `macos` to every part, and
        # `subjects` only narrows a pull request's macOS subset.
        assert "steps.macos" not in changes["outputs"]["run"] and "steps.subjects" not in changes["outputs"]["run"]
        for step in changes["steps"]:
            if "run" in step and (name, step.get("id")) not in {("plugin-test", "macos"), ("plugin-test", "subjects")}:
                assert step["run"].startswith(allowed), (name, step["run"])


def test_a_push_run_of_plugin_test_runs_every_part_of_the_suite_on_macos(tmp_path):
    """macOS's jobs come from the `changes` job, so a push must always get exactly the parts that make up the
    whole suite: with one missing, `plugin-test` would be green with tests that never ran on macOS."""
    from tests._suite_parts import PARTS, part_of

    jobs = _workflows()["plugin-test"]["jobs"]
    (step,) = [s for s in jobs["changes"]["steps"] if s.get("id") == "macos"]
    assert step == {"id": "macos", "run": ".github/scripts/macos-parts.sh"}
    assert jobs["changes"]["outputs"]["macos_parts"] == "${{ steps.macos.outputs.parts }}"
    matrix = jobs["test"]["strategy"]["matrix"]
    assert matrix["os"] == ["macos-latest"]
    assert matrix["part"] == "${{ fromJSON(needs.changes.outputs.macos_parts) }}"
    assert "exclude" not in matrix

    name, _, value = _gate_script(tmp_path, "macos-parts.sh").partition("=")
    parts = json.loads(value)
    assert name == "parts" and sorted(parts) == ["gate", "rest"] == sorted(PARTS)
    # Together they are every test file: each is in one of the parts a push runs, by the rule pytest collects with.
    tests = REAL_REPO / "plugin" / "engine" / "tests"
    files = [p.relative_to(tests) for p in tests.rglob("test_*.py")]
    assert len(files) > 500
    assert {part_of(p) for p in files} == set(parts)
    # Both pytest steps run the part the job is named for, and `plugin-test` waits for every one of these jobs.
    runs = [s for s in jobs["test"]["steps"] if "bin/pytest" in str(s.get("run", ""))]
    assert [s["env"]["SUITE_PART"] for s in runs] == ["${{ matrix.part != 'all' && matrix.part || '' }}"] * 2
    assert "test" in jobs["plugin-test"]["needs"]
