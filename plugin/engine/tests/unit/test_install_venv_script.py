"""Behavioral test for scripts/install-venv.sh with a fake uv (spec E5)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from textwrap import dedent

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "install-venv.sh"
PLUGIN_ROOT = SCRIPT.parents[1]


def _fake_uv(tmp_path: Path) -> Path:
    """Records every invocation and fakes the two things the script needs:
    `uv venv` creates bin/python, `uv pip install` creates bin/scoutctl."""
    uv = tmp_path / "fakebin" / "uv"
    uv.parent.mkdir()
    uv.write_text(
        dedent(
            """\
            #!/bin/bash
            echo "uv $*" >> "$FAKE_UV_LOG"
            case "$1" in
              venv)
                target="${@: -1}"
                mkdir -p "$target/bin"
                printf '#!/bin/sh\\n' > "$target/bin/python"
                chmod +x "$target/bin/python" ;;
              pip)
                py=""; while [ $# -gt 0 ]; do
                  [ "$1" = "--python" ] && py="$2"; shift; done
                printf '#!/bin/sh\\n' > "$(dirname "$py")/scoutctl"
                chmod +x "$(dirname "$py")/scoutctl" ;;
            esac
            """
        ),
        encoding="utf-8",
    )
    uv.chmod(0o755)
    return uv


def test_uses_uv_into_scout_venv_dir_with_requested_extras(tmp_path):
    uv = _fake_uv(tmp_path)
    venv = tmp_path / "share" / "scout" / "venv" / "0.10.0"
    log = tmp_path / "uv.log"
    proc = subprocess.run(
        ["bash", str(SCRIPT)],
        env={
            "HOME": str(tmp_path / "home"),
            "PATH": "/usr/bin:/bin",
            "SCOUT_UV": str(uv),
            "SCOUT_VENV_DIR": str(venv),
            "SCOUT_VENV_EXTRAS": "full",
            "FAKE_UV_LOG": str(log),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = log.read_text().splitlines()
    assert lines[0] == f"uv venv --python 3.12 {venv}"
    assert lines[1] == f"uv pip install --python {venv}/bin/python --quiet -e {PLUGIN_ROOT}/engine[full]"
    assert (venv / "bin" / "scoutctl").exists()
    assert f"ok: venv ready at {venv}" in proc.stdout


def _run_copy(
    tmp_path: Path, *args: str, extras: str | None = None
) -> tuple[subprocess.CompletedProcess[str], Path, str]:
    """Run the script from a COPY of the tree so the developer's real .venv is
    untouched; return the process, the copied plugin root and the fake-uv log."""
    import shutil

    root = tmp_path / "plugin"
    (root / "engine").mkdir(parents=True)
    (root / "scripts").mkdir()
    shutil.copy(SCRIPT, root / "scripts" / "install-venv.sh")
    uv = _fake_uv(tmp_path)
    log = tmp_path / "uv.log"
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin", "SCOUT_UV": str(uv), "FAKE_UV_LOG": str(log)}
    if extras is not None:
        env["SCOUT_VENV_EXTRAS"] = extras
    proc = subprocess.run(
        ["bash", str(root / "scripts" / "install-venv.sh"), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, root, log.read_text() if log.exists() else ""


def test_defaults_to_plugin_root_venv_and_runtime_only(tmp_path):
    """Default location is unchanged so /scout-update keeps working, and the
    default install is the runtime dependencies alone: no `[dev]` tools in a
    venv that only runs Scout (install.sh, /scout-setup, self-update)."""
    proc, root, log = _run_copy(tmp_path)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert f"uv venv --python 3.12 {root}/.venv" in log
    assert log.splitlines()[1].endswith(f"--quiet -e {root}/engine")
    assert "[" not in log.splitlines()[1]
    assert "installing scout-engine in editable mode" in proc.stdout


def test_dev_flag_adds_the_dev_extra(tmp_path):
    proc, root, log = _run_copy(tmp_path, "--dev")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert log.splitlines()[1].endswith(f"-e {root}/engine[dev]")


def test_dev_flag_appends_to_requested_extras(tmp_path):
    proc, root, log = _run_copy(tmp_path, "--dev", extras="full")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert log.splitlines()[1].endswith(f"-e {root}/engine[full,dev]")


def test_dev_via_extras_env_still_works(tmp_path):
    proc, root, log = _run_copy(tmp_path, extras="dev")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert log.splitlines()[1].endswith(f"-e {root}/engine[dev]")


def test_unknown_argument_fails_before_touching_anything(tmp_path):
    proc, root, log = _run_copy(tmp_path, "--bogus")
    assert proc.returncode == 2
    assert "unknown argument: --bogus" in proc.stderr
    assert log == ""
    assert not (root / ".venv").exists()


def test_no_builder_leaves_an_existing_venv_untouched(tmp_path):
    """Neither uv nor a Python >= 3.11: fail with the uv hint BEFORE removing
    the old venv (final review, deferred A6 minor). PATH is a dir holding only
    the tools the script needs up to that point — plus rm/mkdir so a
    regression really deletes — and a python3 that fails the >= 3.11 check,
    standing in for Apple's 3.9."""
    import shutil

    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("dirname", "cat", "rm", "mkdir"):
        found = shutil.which(name)
        assert found, name
        (tools / name).symlink_to(found)
    python3 = tools / "python3"
    python3.write_text("#!/bin/sh\n# reports 3.9: fails the >= 3.11 probe\nexit 1\n", encoding="utf-8")
    python3.chmod(0o755)
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "marker").write_text("working venv\n", encoding="utf-8")
    proc = subprocess.run(
        ["/bin/bash", str(SCRIPT)],
        env={"HOME": str(tmp_path / "home"), "PATH": str(tools), "SCOUT_VENV_DIR": str(venv)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "uv" in proc.stderr
    assert (venv / "bin" / "marker").read_text(encoding="utf-8") == "working venv\n"


def _existing_venv(tmp_path: Path, check_exit: int) -> Path:
    """A venv already built: a scoutctl, a marker, and a python whose dependency check exits ``check_exit``
    (0 current, 1 a dependency missing, 3 installed from another tree)."""
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "scoutctl").write_text("#!/bin/sh\n", encoding="utf-8")
    (venv / "bin" / "scoutctl").chmod(0o755)
    (venv / "bin" / "python").write_text(f"#!/bin/sh\nexit {check_exit}\n", encoding="utf-8")
    (venv / "bin" / "python").chmod(0o755)
    (venv / "bin" / "marker").write_text("dev tools\n", encoding="utf-8")
    return venv


def _if_stale(tmp_path: Path, venv: Path, *args: str) -> tuple[subprocess.CompletedProcess[str], str]:
    uv = _fake_uv(tmp_path)
    log = tmp_path / "uv.log"
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--if-stale", *args],
        env={
            "HOME": str(tmp_path / "home"),
            "PATH": "/usr/bin:/bin",
            "SCOUT_UV": str(uv),
            "SCOUT_VENV_DIR": str(venv),
            "FAKE_UV_LOG": str(log),
        },  # fmt: skip
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return proc, log.read_text() if log.exists() else ""


def test_if_stale_keeps_a_current_venv(tmp_path):
    venv = _existing_venv(tmp_path, 0)
    proc, log = _if_stale(tmp_path, venv)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "is current" in proc.stdout and log == ""
    assert (venv / "bin" / "marker").exists()


def test_if_stale_installs_a_missing_dependency_in_place(tmp_path):
    """A `git pull` that adds a dependency (#1043: linkify-it-py): installed into the venv as it is, so a
    contributor's [dev] tools stay; never rebuilt."""
    venv = _existing_venv(tmp_path, 1)
    proc, log = _if_stale(tmp_path, venv)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert log.splitlines() == [f"uv pip install --python {venv}/bin/python --quiet -e {PLUGIN_ROOT}/engine"]
    assert (venv / "bin" / "marker").exists()


def test_if_stale_passes_the_requested_extras_to_the_check(tmp_path):
    venv = _existing_venv(tmp_path, 0)
    seen = tmp_path / "seen"
    (venv / "bin" / "python").write_text(f'#!/bin/sh\nfor a; do :; done\necho "$a" > "{seen}"\n', encoding="utf-8")
    proc, log = _if_stale(tmp_path, venv, "--dev")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert seen.read_text(encoding="utf-8") == "dev\n" and log == ""


def test_if_stale_leaves_a_venv_from_another_tree_alone(tmp_path):
    venv = _existing_venv(tmp_path, 3)
    proc, log = _if_stale(tmp_path, venv)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "another tree" in proc.stdout and log == ""


def test_if_stale_builds_a_missing_venv(tmp_path):
    venv = tmp_path / "venv"
    proc, log = _if_stale(tmp_path, venv)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert log.splitlines()[0] == f"uv venv --python 3.12 {venv}"


def test_the_dependency_check_reads_this_engines_pyproject(tmp_path):
    """The check itself, run with this venv's python against pyproject files: a declared package or an extra's
    package missing is stale, an install from another tree is left alone."""
    import re
    import sys

    check = re.search(r"^DEPS_CHECK='\n(.*?)^'$", SCRIPT.read_text(encoding="utf-8"), re.S | re.M)
    assert check is not None
    engine = PLUGIN_ROOT / "engine"

    def run(deps: str, tree: Path = engine, *, optional: str = "", extras: str = "") -> int:
        pp = tmp_path / "pyproject.toml"
        pp.write_text(
            f"[project]\ndependencies = [{deps}]\n[project.optional-dependencies]\n{optional}\n", encoding="utf-8"
        )
        argv = [sys.executable, "-I", "-c", check.group(1), str(pp), str(tree), extras]
        return subprocess.run(argv, check=False).returncode

    assert run('"pyyaml>=6.0"') == 0
    assert run('"not-a-real-package-x"') == 1
    assert run('"rich[jupyter]"') == 1  # rich is there, its jupyter extra's packages aren't
    assert run('"pyyaml>=6.0"', tmp_path) == 3

    # An extra's packages count only when that extra is asked for (`--dev --if-stale`).
    optional = 'dev = ["pytest", "not-a-real-package-x"]\nsign-in = ["pytest"]'
    assert run('"pyyaml>=6.0"', optional=optional) == 0
    assert run('"pyyaml>=6.0"', optional=optional, extras="dev") == 1
    assert run('"pyyaml>=6.0"', optional=optional, extras="sign_in, dev") == 1
    assert run('"pyyaml>=6.0"', optional=optional, extras="sign_in") == 0
    assert run('"pyyaml>=6.0"', optional='dev = ["pytest>=99"]', extras="dev") == 1

    # A version outside the declared bounds is stale too: an in-place venv upgrades when a floor is raised.
    import importlib.metadata as md

    major, minor = (int(n) for n in md.version("pyyaml").split(".")[:2])
    assert run(f'"pyyaml>={major}.{minor + 1}"') == 1
    assert run(f'"pyyaml>={major}"') == 0
    assert run(f'"pyyaml>=5.4,<{major}.{minor}.0"') == 1
    assert run(f'"pyyaml>=5.4, <{major + 1}; python_version >= \\"3.11\\""') == 0


def test_the_engine_requires_pyyaml_6_0_5():
    import tomllib

    with (PLUGIN_ROOT / "engine" / "pyproject.toml").open("rb") as f:
        assert "pyyaml>=6.0.5" in tomllib.load(f)["project"]["dependencies"]
