"""scout.kb.hook_paths: the ssh folder a run's git reads, ``$GIT_CONFIG_SYSTEM``, and the Homebrew and claude
trees the runners start programs from (review of #642). Homebrew is stood in by folders under tmp_path, so the
answer doesn't depend on what this machine has installed."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scout.kb import hook_paths


def test_ssh_dir_follows_home(tmp_path: Path) -> None:
    assert hook_paths.ssh_dir({"HOME": str(tmp_path)}) == tmp_path / ".ssh"
    assert hook_paths.ssh_dir({}) == Path.home() / ".ssh"


def test_git_config_system_is_named_even_without_a_git(tmp_path: Path) -> None:
    system = str(tmp_path / "gitconfig-system")
    env = {"GIT_CONFIG_SYSTEM": system, "PATH": str(tmp_path / "no-git"), "HOME": str(tmp_path)}
    found = hook_paths.git_config_files(env, deadline=0)  # out of time at once: only what the env names
    assert found == [(system, False)]


def _brew(prefix: Path, *subs: str) -> Path:
    for sub in subs:
        (prefix / sub).mkdir(parents=True)
    return prefix


def test_runner_programs_keeps_each_writable_brew_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    whole = _brew(tmp_path / "brew-whole", "bin", "lib", "Cellar")
    part = _brew(tmp_path / "brew-part", "bin", "sbin")
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", (str(whole), str(part), str(tmp_path / "no-brew")))
    monkeypatch.setattr(hook_paths.os, "access", lambda p, _mode: os.fspath(p) != str(part) and "sbin" not in str(p))
    out = hook_paths.runner_programs({"PATH": ""}, home)
    want = [whole / "bin", whole / "lib", whole / "Cellar", part / "bin"]  # part's sbin isn't writable
    assert out == [os.path.realpath(p) for p in want]


def test_runner_programs_names_each_tree_once_and_never_home_or_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    local_bin = home / ".local" / "bin"
    local_bin.mkdir(parents=True)
    claude = local_bin / "claude"
    claude.write_text("#!/bin/sh\n", encoding="utf-8")
    claude.chmod(0o755)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", ())
    # claude in ~/.local/bin itself: its folder is the one already kept, named once.
    assert hook_paths.runner_programs({"SCOUT_CLAUDE_BIN": str(claude)}, home) == [os.path.realpath(local_bin)]
    # claude right in the home folder: the home itself is never a tree to protect.
    at_home = home / "claude"
    at_home.write_text("#!/bin/sh\n", encoding="utf-8")
    assert hook_paths.runner_programs({"SCOUT_CLAUDE_BIN": str(at_home)}, home) == [os.path.realpath(local_bin)]


def test_runner_programs_keeps_the_versions_folder_of_a_native_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    versions = home / ".local" / "share" / "claude" / "versions"
    versions.mkdir(parents=True)
    claude = versions / "2.1.0"  # the native installer: each version is one binary, side by side
    claude.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", ())
    out = hook_paths.runner_programs({"SCOUT_CLAUDE_BIN": str(claude)}, home)
    assert out == [os.path.realpath(versions.parent)]  # every version, not only this one
