"""The run sandbox's login-store denies against the real kernel (macOS; 2026-11-28).

A scratch HOME with a made-up gh login and git credential store, and a stand-in git-credential helper: under the
profile, no process reads, copies or moves the stores, and no git-credential-* program starts, while gh's other
neighbours and ordinary files stay readable. Nothing reads the real HOME or a real login.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.sandbox import profile as sbx
from tests.integration.test_run_sandbox_kernel import World

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")


@pytest.fixture
def world(tmp_path: Path) -> World:
    home = tmp_path.resolve() / "home"
    (home / ".config" / "gh").mkdir(parents=True)
    (home / ".config" / "gh" / "hosts.yml").write_text("github.com:\n  oauth_token: gho_fake\n  user: alex\n")
    (home / ".config" / "other").mkdir(parents=True)
    (home / ".config" / "other" / "x.txt").write_text("fine\n")
    (home / ".git-credentials").write_text("https://alex:fake@example.invalid\n")
    (home / ".netrc").write_text("machine example.invalid login alex password fake\n")
    return World(tmp_path.resolve())


@pytest.mark.parametrize("rel", [".config/gh/hosts.yml", ".git-credentials", ".netrc"])
def test_a_store_cant_be_read(world: World, rel: str) -> None:
    out = world.sh(f'cat "$HOME/{rel}"')
    assert out.returncode != 0 and "fake" not in out.stdout
    assert world.sh(f'cp "$HOME/{rel}" "$TMPDIR/scout-copy-$$" && cat "$TMPDIR/scout-copy-$$"').returncode != 0


def test_a_store_cant_be_moved_to_be_read(world: World) -> None:
    assert world.sh('mv "$HOME/.config/gh" "$HOME/gh-moved"').returncode != 0
    assert world.sh('mv "$HOME/.config" "$HOME/config-moved"').returncode != 0
    assert (world.home / ".config" / "gh" / "hosts.yml").exists()


def test_a_store_cant_be_written(world: World) -> None:
    assert world.sh('echo x >> "$HOME/.config/gh/hosts.yml"').returncode != 0
    assert (
        world.sh('mkdir -p "$HOME/.config/git" && echo "https://a:b@x" > "$HOME/.config/git/credentials"').returncode
        != 0
    )


def test_the_neighbours_stay_readable(world: World) -> None:
    out = world.sh('cat "$HOME/.config/other/x.txt"')
    assert out.returncode == 0 and out.stdout == "fine\n"


def test_a_credential_helper_cant_start(world: World, tmp_path: Path) -> None:
    helper = tmp_path / "bin" / "git-credential-standin"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\necho password=fake\n")
    helper.chmod(0o755)
    other = tmp_path / "bin" / "ordinary-tool"
    other.write_text("#!/bin/sh\necho ran\n")
    other.chmod(0o755)
    out = world.sh(f"{helper} get")
    assert out.returncode != 0 and "password=fake" not in out.stdout
    assert world.sh(str(other)).stdout == "ran\n"
