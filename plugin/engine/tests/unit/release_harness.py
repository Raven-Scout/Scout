"""A throwaway Scout-shaped repo plus stub signing/publishing tools for testing scripts/release.sh.

SAFETY: the script runs with PATH = <stubs>:<realbin>, where realbin holds symlinks to a short allowlist
of harmless tools. No real codesign, xcrun, xcodebuild, security, spctl, hdiutil, ditto or gh is
reachable, so a missing stub fails loudly instead of signing, notarizing or publishing anything.

Stub knobs (env): FAKE_NO_ENGINE, FAKE_ENGINE_VERSION, FAKE_APPCAST, FAKE_NOTARY_EXIT, FAKE_GH_EXIT,
FAKE_XCODEBUILD_EXIT, and FAKE_LATEST (what `gh api …/releases/latest` reports).

`gh run list` (the CI gate, #920) prints `stubs/runs.json`: every required workflow passed, on push (what
finalize reads) and on pull_request (what rc reads). FAKE_RUNS_DIR
makes the Nth call print `$FAKE_RUNS_DIR/N.json` (else `last.json`), and FAKE_RUN_LIST_EXIT makes it fail
the way a signed-out or offline gh does; FAKE_RUN_LIST_FAIL_CALLS="2 3" fails only those calls.
`gh run view ID --json jobs` prints the matching `N.jobs-ID.json` (`runs.jobs-ID.json`): see write_ci.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from textwrap import dedent

REAL_REPO = Path(__file__).resolve().parents[4]
SCRIPT = REAL_REPO / "scripts" / "release.sh"
ENGINE = REAL_REPO / "plugin" / "engine"

_SAFE_TOOLS = (
    "bash sh env git date mkdir rm rmdir cp mv ln ls cat grep sed awk tr head tail dirname basename "
    "mktemp printf echo sort wc uname find xargs readlink chmod touch cut tee true false test expr id"
).split()
# What `gh run list --commit SHA --json …` prints when every workflow release.sh requires passed.
REQUIRED_CI = ("plugin-test", "contract", "plugin-lint", "app-ci")
# Each required workflow's job that runs its tests, by `name:`; its aggregate job is named like the workflow.
_TEST_JOB = {"plugin-test": "test (3.12)", "contract": "verify", "plugin-lint": "lint", "app-ci": "ScoutTests"}
XCODE_27 = "ScoutTests (Xcode 27, non-blocking)"  # app-ci's advisory job, on push runs only
_NOT_DONE = ("in_progress", "queued", "waiting")
_FAILED = ("failure", "timed_out")


def _job(name: str, state: str) -> dict[str, object]:
    done = state not in _NOT_DONE
    return {"name": name, "status": "completed" if done else state, "conclusion": state if done else ""}


def _jobs(workflow: str, state: str, advisory: str | None) -> list[dict[str, object]]:
    """The jobs `gh run view RUN --json jobs` lists for a run of WORKFLOW whose test job ended STATE."""
    if state == "startup_failure":
        return []  # the workflow never started a job
    jobs = [_job("changes", "success"), _job(_TEST_JOB[workflow], state)]
    if advisory is not None:
        jobs.append(_job(XCODE_27, advisory))
    if state in _NOT_DONE:
        return jobs  # the aggregate waits on the test job, so it has not been created yet
    aggregate = {"success": "success", "skipped": "skipped"}.get(state, "failure" if state in _FAILED else state)
    return [*jobs, _job(workflow, aggregate)]


def ci_runs(event: str = "push", *, xcode_27: str = "success", **conclusions: str) -> list[dict[str, object]]:
    """A `gh run list` result: one completed `event` run per required workflow, passed unless named here.

    A conclusion of "in_progress", "queued" or "waiting" gives a run that has not finished; "absent" drops it.
    Push runs are 1001…1004, pull_request runs 2001…2004.

    Each run also carries `_jobs`, which gh's run list never prints and release_ci ignores: what
    `gh run view RUN --json jobs` prints for it. A push run of app-ci has the advisory Xcode 27 job, ended
    `xcode_27`: when that alone fails, the run's conclusion is failure although every gating job passed
    (v0.18.33); when it is still going, so is the run."""
    runs: list[dict[str, object]] = []
    for i, name in enumerate(REQUIRED_CI, start=1):
        state = conclusions.get(name.replace("-", "_"), "success")
        if state == "absent":
            continue
        advisory = xcode_27 if name == "app-ci" and event == "push" else None
        jobs = _jobs(name, state, advisory)
        if state in _NOT_DONE or advisory in _NOT_DONE:
            status, conclusion = state if state in _NOT_DONE else "in_progress", ""
        elif state == "success" and advisory is not None and advisory != "success":
            status, conclusion = "completed", "failure" if advisory in _FAILED else advisory
        else:
            status, conclusion = "completed", state
        run_id = (1000 if event == "push" else 2000) + i
        runs.append(
            {
                "databaseId": run_id,
                "workflowName": name,
                "status": status,
                "conclusion": conclusion,
                "createdAt": "2026-12-10T12:00:00Z",
                "event": event,
                "url": f"https://github.com/Raven-Scout/Scout/actions/runs/{run_id}",
                "_jobs": jobs,
            }
        )
    return runs


def write_ci(directory: Path, prefix: str, runs: list[dict[str, object]]) -> None:
    """Write what the stub's `gh run list` prints (PREFIX.json) and, for each run, what its
    `gh run view` prints (PREFIX.jobs-ID.json)."""
    (directory / f"{prefix}.json").write_text(json.dumps(runs), encoding="utf-8")
    for run in runs:
        jobs = {"jobs": run.get("_jobs", [])}
        (directory / f"{prefix}.jobs-{run['databaseId']}.json").write_text(json.dumps(jobs), encoding="utf-8")


_STUBBED = ("gh", "xcodebuild", "codesign", "xcrun", "spctl", "hdiutil", "ditto", "security", "shellcheck")

_STUB = dedent(
    """\
    #!/bin/bash
    name="$(basename "$0")"
    echo "$name $*" >> "$FAKE_LOG"
    case "$name" in
      security) echo '  1) ABCDEF "Developer ID Application: Test (TEAMID)"' ;;
      xcodebuild)
        if [ -n "${FAKE_XCODEBUILD_EXIT:-}" ]; then
          echo "error: fake compile failure" >&2
          exit "$FAKE_XCODEBUILD_EXIT"
        fi
        dd=""; proj=""; prev=""
        for a in "$@"; do
          [ "$prev" = "-derivedDataPath" ] && dd="$a"
          [ "$prev" = "-project" ] && proj="$a"
          prev="$a"
        done
        wt="${proj%/apps/macos/Scout.xcodeproj}"
        app="$dd/Build/Products/Release/Scout.app"
        mkdir -p "$app/Contents/Resources"
        if [ -z "${FAKE_NO_ENGINE:-}" ]; then
          pin="$wt/plugin/.claude-plugin/plugin.json"
          ev="$(grep '"version"' "$pin" | head -1 | sed -E 's/.*"version": *"([^"]+)".*/\\1/')"
          printf '{"version": "%s"}\\n' "${FAKE_ENGINE_VERSION:-$ev}" > "$app/Contents/Resources/engine-release.json"
        fi
        [ -n "${FAKE_APPCAST:-}" ] && echo '<rss/>' > "$dd/appcast.xml"
        exit 0 ;;
      xcrun) [ "$1" = notarytool ] && exit "${FAKE_NOTARY_EXIT:-0}"; exit 0 ;;
      hdiutil) for last in "$@"; do :; done; mkdir -p "$(dirname "$last")"; : > "$last" ;;
      gh)
        case "$1 $2" in
          "pr create") echo "https://github.com/Raven-Scout/Scout/pull/999" ;;
          "release create")
            [ -n "${FAKE_GH_EXIT:-}" ] && exit "$FAKE_GH_EXIT"
            for a in "$@"; do case "$a" in *scout-release.json) cp "$a" "$FAKE_LOG.manifest" ;; esac; done
            prev=""
            for a in "$@"; do [ "$prev" = "--notes-file" ] && cp "$a" "$FAKE_LOG.notes"; prev="$a"; done
            prerelease=""
            for a in "$@"; do [ "$a" = "--prerelease" ] && prerelease=1; done
            [ -n "$prerelease" ] || echo "$3" > "$FAKE_LOG.latest" ;;
          "run list")
            n="$(grep -c '^gh run list' "$FAKE_LOG")"
            case " ${FAKE_RUN_LIST_FAIL_CALLS:-} " in *" $n "*) FAKE_RUN_LIST_EXIT=1 ;; esac
            if [ -n "${FAKE_RUN_LIST_EXIT:-}" ]; then
              echo "error connecting to api.github.com" >&2
              exit "$FAKE_RUN_LIST_EXIT"
            fi
            if [ -n "${FAKE_RUNS_DIR:-}" ]; then
              [ -f "$FAKE_RUNS_DIR/$n.json" ] || n=last
              cat "$FAKE_RUNS_DIR/$n.json"
            else
              cat "$(dirname "$0")/runs.json"
            fi ;;
          "run view")
            # The jobs of run $3 as the latest `gh run list` call saw it.
            n="$(grep -c '^gh run list' "$FAKE_LOG")"
            if [ -n "${FAKE_RUNS_DIR:-}" ]; then
              f="$FAKE_RUNS_DIR/$n.jobs-$3.json"
              [ -f "$FAKE_RUNS_DIR/$n.json" ] || f="$FAKE_RUNS_DIR/last.jobs-$3.json"
            else
              f="$(dirname "$0")/runs.jobs-$3.json"
            fi
            if [ -f "$f" ]; then cat "$f"; else echo "HTTP 404: run $3 not found" >&2; exit 1; fi ;;
          "api repos/Raven-Scout/Scout/releases/latest")
            if [ -n "${FAKE_LATEST:-}" ]; then echo "$FAKE_LATEST"; else cat "$FAKE_LOG.latest"; fi ;;
        esac ;;
    esac
    exit 0
    """
)


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).parent.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text, encoding="utf-8")


def _seed(root: Path, version: str) -> None:
    _write(root, "plugin/.claude-plugin/plugin.json", f'{{\n  "name": "scout",\n  "version": "{version}"\n}}\n')
    _write(
        root,
        ".claude-plugin/marketplace.json",
        f'{{\n  "name": "scout-plugin",\n  "plugins": [\n    {{\n      "name": "scout",\n'
        f'      "source": {{\n        "source": "git-subdir",\n'
        f'        "url": "https://github.com/Raven-Scout/Scout.git",\n'
        f'        "path": "plugin",\n        "ref": "stable"\n      }},\n'
        f'      "version": "{version}"\n    }}\n  ]\n}}\n',
    )
    _write(
        root,
        "plugin/.claude-plugin/marketplace.json",
        f'{{\n  "name": "scout-plugin",\n  "plugins": [\n    {{\n      "name": "scout",\n'
        f'      "source": "./",\n      "version": "{version}"\n    }}\n  ]\n}}\n',
    )
    _write(root, "plugin/engine/pyproject.toml", f'[project]\nname = "scout-engine"\nversion = "{version}"\n')
    _write(root, "plugin/engine/scout/__init__.py", f'__version__ = "{version}"\n')
    _write(
        root,
        "apps/macos/Scout.xcodeproj/project.pbxproj",
        "".join(f"\t\t\t\tMARKETING_VERSION = {version};\n" for _ in range(4)),
    )
    _write(root, "plugin/CHANGELOG.md", "# Changelog\n")
    _write(root, "apps/macos/CHANGELOG.md", "# Changelog\n")
    for frag_dir in ("plugin/changelog.d", "apps/macos/changelog.d"):  # the README keeps the directory
        _write(root, f"{frag_dir}/README.md", "# Changelog fragments\n")
    # What merged PRs left for the next release: one entry for each changelog.
    _write(root, "plugin/changelog.d/seed.added.md", "- a plugin thing\n")
    _write(root, "apps/macos/changelog.d/seed.added.md", "- an app thing\n")
    _write(root, ".gitignore", ".release/\n.eval-results/\n")
    (root / "scripts").mkdir(exist_ok=True)
    shutil.copy2(SCRIPT, root / "scripts" / "release.sh")


@dataclass
class Repo:
    root: Path
    origin: Path
    log: Path
    env: dict[str, str]

    def run(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {**self.env, **(extra_env or {})}
        return subprocess.run(
            ["bash", str(self.root / "scripts" / "release.sh"), *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
        )

    def calls(self) -> list[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []


def make_repo(
    tmp_path: Path,
    *,
    origin_url: str | None = None,
    version: str = "0.14.0",
    app_release: str | None = None,
    after_release: str = "feat: a feature after the last release",
) -> Repo:
    """A throwaway Scout repo whose last release is plugin/v{version}, followed by one `after_release` commit.

    origin's `stable` (the branch marketplace installs read) points at that last release.

    `app_release` puts an older app/vX.Y.Z before it, then an app-only feat: commit that no release shipped:
    the state after plugin/v0.15.0 shipped without the app.
    """
    stubs, realbin = tmp_path / "stubs", tmp_path / "realbin"
    stubs.mkdir()
    realbin.mkdir()
    for name in _STUBBED:
        (stubs / name).write_text(_STUB, encoding="utf-8")
        (stubs / name).chmod(0o755)
    write_ci(stubs, "runs", ci_runs() + ci_runs("pull_request"))
    for tool in _SAFE_TOOLS:
        found = shutil.which(tool)
        if found:
            (realbin / tool).symlink_to(found)
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    root = tmp_path / "Scout"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    if app_release:
        _write(root, "apps/macos/CHANGELOG.md", "# Changelog\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "chore: the app's last release")
        _git(root, "tag", f"app/v{app_release}")
        _write(root, "apps/macos/Scout/Unshipped.swift", "// shipped by no release yet\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "feat(app): an app feature no release has shipped")
    _seed(root, version)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "chore: seed")
    _git(root, "tag", f"plugin/v{version}")
    _git(root, "commit", "-q", "--allow-empty", "-m", after_release)
    _git(root, "remote", "add", "origin", str(origin))
    _git(root, "push", "-q", "origin", "main", "--tags")
    _git(root, "push", "-q", "origin", f"plugin/v{version}^{{commit}}:refs/heads/stable")
    _git(root, "branch", "-q", "--set-upstream-to=origin/main", "main")
    if origin_url:
        # Make origin *claim* another repo, so the slug check sees it. Such a test never fetches, and
        # insteadOf rewrites any github.com URL to a path under the bare origin, so a stray fetch
        # fails locally instead of reaching GitHub. `config --get remote.origin.url` still shows the claim.
        _git(root, "config", "remote.origin.url", origin_url)
        _git(root, "config", f"url.{origin}.insteadOf", "https://github.com/")
    log = tmp_path / "calls.log"
    env = {
        "PATH": f"{stubs}:{realbin}",
        "HOME": str(tmp_path / "home"),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "FAKE_LOG": str(log),
        "SCOUT_PY": sys.executable,
        "PYTHONPATH": str(ENGINE),
        "SCOUT_RELEASE_SKIP_LINT": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    if not origin_url:
        env["SCOUT_REPO_SLUG"] = "Raven-Scout/Scout"
    (tmp_path / "home").mkdir()
    return Repo(root=root, origin=origin, log=log, env=env)
