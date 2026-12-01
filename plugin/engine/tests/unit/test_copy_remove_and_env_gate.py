"""kb-read-gate: a copy program that removes its sources, and options a program reads from the environment.

Two findings from the security review of #842. ``rm -r .git/hooks`` was denied while ``zip -rm``,
``rsync --remove-source-files``, ``7z a -sdel`` and ``tar --remove-files`` removed the same folder unjudged: a
copy program's removed sources are now judged as rm's operands are. And ``UNZIP="-d $HOME" unzip -o z.zip``, run
from another folder, extracted over the startup files: the options unzip, zip and GNU tar read from the
environment, the backup suffix GNU cp, mv, ln and install read there, and the command rsync runs for RSYNC_RSH are
now judged as if they were on the command line.
"""

# ruff: noqa: F811  (the fixtures are test_copy_extract_write_gate's, imported below)
from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb import live_run
from scout.kb.other_reads import EVERYWHERE, copy_writes
from tests.unit.test_copy_extract_write_gate import (  # noqa: F401  (fixtures)
    _bash,
    _denied,
    brew,
    home,
    scratch,
    vault,
)

# ----- F5: a program that removes its own sources ------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        "zip -rm {S}/a.zip .git/hooks",
        "zip -r -m {S}/a.zip .git/hooks",
        "zip --move -r {S}/a.zip .git/hooks",
        "zip -m {S}/a.zip {home}/.zshrc",
        "zip -m {S}/a.zip {S}/x .git/config",
        "zip -rm {S}/a.zip .",
        "cd .git && zip -rm {S}/a.zip hooks",
        "find . -name pre-commit | zip -m {S}/a.zip -@",  # the names aren't in the command
        "zip -Rm {S}/a.zip '*'",  # every match below the vault's root
        "rsync --remove-source-files .git/hooks/pre-commit {S}/",
        "rsync -a --remove-source-files .git/hooks/ {S}/h/",
        "rsync --remove-source-files {home}/.zshrc {S}/",
        "rsync --remove-source-files {S}/x scripts/scoutctl {S}/",
        "rsync --remove-source {home}/.zshrc {S}/",  # an abbreviation rsync's popt takes
        "7z a -sdel {S}/a.7z .git/hooks",
        "7z a {S}/a.7z .git/hooks -sdel",
        "7z a -SDEL {S}/a.7z {home}/.zshrc",
        "7z u -sdel {S}/a.7z {home}/.claude/settings.json",
        "7z a -sdel {S}/a.7z",  # no names: everything in the folder it runs in
        "7z a -sdel {S}/a.7z @{S}/list",
        "7z a -sdel {S}/a.7z -i!{home}/.zshrc",
        "7za a -sdel {S}/a.7z .git/config",
        "gtar -cf {S}/a.tar --remove-files .git/hooks",
        "tar -cf {S}/a.tar --remove-files .git/hooks",
        "tar cf {S}/a.tar --remove-files {home}/.zshrc",
        "gtar --remove-files -czf {S}/a.tgz -C .git hooks",
        "gtar -cf {S}/a.tar --remove-f {home}/.zshrc",
        "gtar -rf {S}/a.tar --remove-files scripts/scoutctl",
        "gtar -cf {S}/a.tar --remove-files -T {S}/list",
        "env rm -r .git/hooks",  # a program that runs the next one hides neither it nor its operands
        "timeout 5 zip -rm {S}/a.zip .git/hooks",
        "env A=1 nice -n 10 cp {S}/x {home}/.zshrc",
    ],
)
def test_a_program_that_removes_its_sources_is_judged_as_rm_is(
    vault: Path, home: Path, scratch: Path, form: str
) -> None:
    (scratch / "x").write_text("x\n")
    _denied(_bash(vault, form.format(S=scratch, home=home)))


@pytest.mark.parametrize(
    "form",
    [
        "zip -rm {S}/a.zip {S}/old",
        "zip -m {S}/a.zip {S}/x",
        "cd {S} && zip -rm a.zip old",
        "zip -r {S}/a.zip notes",  # no -m: the vault's notes are only read
        "rsync -a --remove-source-files {S}/old/ {S}/new/",
        "7z a -sdel {S}/a.7z {S}/old",
        "gtar -czf {S}/a.tgz --remove-files -C {S} old",
        "tar -cf {S}/a.tar --remove-files {S}/old",
    ],
)
def test_moving_scratch_files_into_an_archive_passes(vault: Path, scratch: Path, form: str) -> None:
    (scratch / "old").mkdir()
    (scratch / "x").write_text("x\n")
    assert _bash(vault, form.format(S=scratch)) is None


@pytest.mark.parametrize(
    ("name", "args", "removed"),
    [
        ("zip", ["-rm", "a.zip", "d", "e"], ["d", "e"]),
        ("zip", ["-r", "a.zip", "d"], []),
        ("zip", ["a.zip", "f", "--move"], ["f"]),
        ("rsync", ["--remove-source-files", "a", "b", "dst/"], ["a", "b"]),
        ("rsync", ["--remove-source-files", "host:a", "dst/"], ["~/a"]),
        ("rsync", ["-a", "a", "dst/"], []),
        ("7z", ["a", "-sdel", "a.7z", "d"], ["d"]),
        ("7z", ["a", "-sdel", "a.7z"], ["."]),
        ("7z", ["x", "-sdel", "a.7z"], []),
        ("gtar", ["-cf", "a.tar", "--remove-files", "-C", "base", "d"], ["base/d"]),
        ("tar", ["cf", "a.tar", "--remove-files", "d"], ["d"]),
        ("gtar", ["-xf", "a.tar", "--remove-files"], []),
    ],
)
def test_copy_writes_names_the_sources_a_program_removes(name: str, args: list[str], removed: list[str]) -> None:
    found = copy_writes(name, args)
    assert found is not None
    assert found.removed == removed


def test_without_a_gate_a_removed_git_folder_is_still_named() -> None:
    assert live_run.run_escape("zip -rm /tmp/a.zip .git/hooks") == ".git/hooks"


# ----- F6: options read from the environment -----------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        'cd {S} && UNZIP="-d {home}" unzip -o z.zip',
        'cd {S} && UNZIP="-d ~" unzip -o z.zip',
        'cd {S} && UNZIP="-d $HOME" unzip -o z.zip',
        'cd {S} && UNZIPOPT="-d {home}" unzip -o z.zip',
        'export UNZIP="-d ~"; cd {S} && unzip -o z.zip',
        'export UNZIP; UNZIP="-d ~"; cd {S} && unzip -o z.zip',
        'UNZIP="-d ~"; export UNZIP; cd {S} && unzip -o z.zip',
        'cd {S} && env UNZIP="-d {home}" unzip -o z.zip',
        "cd {S} && env -u A UNZIP=-d{home} timeout 5 unzip -o z.zip",
        "cd {S} && UNZIP=-d{home} nice -n 10 unzip -o z.zip",
        "cd {S} && UNZIP=-: unzip z.zip",
        "cd {S} && UNZIP=-d{home}/.claude unzip z.zip",
        'cd {S} && UNZIP="-d {V}/.git/hooks" unzip z.zip',
        "cd {S} && read UNZIP < opts && export UNZIP && unzip z.zip",  # a value nobody can know
        'cd {S} && UNZIP="$(cat opts)" unzip z.zip',
        'cd {S} && ZIPOPT="-m" zip a.zip {home}/.zshrc',
        'cd {S} && ZIP="-b {V}/.git/hooks" zip a.zip x',
        'cd {S} && ZIPOPT="-O {home}/.zshrc" zip a.zip x',
        'cd {S} && TAR_OPTIONS="-C {home}" gtar -xf a.tar',
        'cd {S} && TAR_OPTIONS="-C {home}" gtar xf a.tar',  # old-style letters: the options still come first
        'cd {S} && TAR_OPTIONS="-C {home}" tar -xf a.tar',
        'cd {S} && TAR_OPTIONS="--directory={V}/.git" gtar -xf a.tar',
        "cd {S} && TAR_OPTIONS=-P gtar -xf a.tar",
        "cd {S} && TAR_OPTIONS=--absolute-names gtar xf a.tar",
        "export TAR_OPTIONS=-P; cd {S} && gtar -xf a.tar",
        "cd {S} && TAR_OPTIONS=--remove-files gtar -cf a.tar {home}/.zshrc",
        "cd {S} && TAR_OPTIONS='-C \"{home}\"' gtar -xf a.tar",  # GNU tar unquotes it: unread, so anywhere
        "cd {S} && TAR_OPTIONS=--no-such-option gtar -xf a.tar",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=rc gcp -b x {home}/.zsh",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=rc cp --backup x {home}/.zsh",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=rc VERSION_CONTROL=simple cp -b x {home}/.zsh",
        "cd {S} && VERSION_CONTROL=simple SIMPLE_BACKUP_SUFFIX=c gmv -b x {home}/.zshr",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=rc gln -sfb x {home}/.zsh",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=rc ginstall -b x {home}/.zsh",
        "cd {S} && export SIMPLE_BACKUP_SUFFIX=.json && cp -b x {home}/.claude/settings",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=/../.zshrc cp -b x {home}/.zsh",
        "cd {S} && gcp -b -S rc x {home}/.zsh",  # the same suffix, on the command line
        "cd {S} && gcp --suffix=rc x {home}/.zsh",
        "cd {S} && gmv -S rc x {home}/.zsh",
        "cd {S} && gln -sf --suffix=rc x {home}/.zsh",
        "cd {S} && rsync -b --suffix=rc x {home}/.zsh",
        "cd {S} && RSYNC_RSH='sh -c \"touch {home}/.zshrc\"' rsync x host:y",
        "cd {S} && RSYNC_RSH='tee {home}/.zshrc' rsync x host:y",
        "export RSYNC_RSH='tee {home}/.zshrc'; cd {S} && rsync x host:y",
        "cd {S} && rsync -e 'tee {home}/.zshrc' x host:y",  # the same command, on the command line
        "cd {S} && rsync --rsh='tee {home}/.zshrc' x host:y",
        "cd {S} && RSYNC_PARTIAL_DIR={V}/.git/hooks rsync --partial x y",
    ],
)
def test_an_option_from_the_environment_is_judged_as_one_on_the_command_line(
    vault: Path, home: Path, scratch: Path, form: str
) -> None:
    (scratch / "x").write_text("x\n")
    _denied(_bash(vault, form.format(S=scratch, home=home, V=vault)))


@pytest.mark.parametrize(
    "form",
    [
        'cd {S} && UNZIP="-q" unzip -o z.zip',
        'cd {S} && UNZIP="-d {S}/out" unzip -o z.zip',
        "export UNZIP=-qq; cd {S} && unzip z.zip -d out",
        'cd {S} && ZIPOPT="-q -9" zip -r a.zip old',
        "cd {S} && TAR_OPTIONS=--no-same-owner gtar -xf a.tar",
        'cd {S} && TAR_OPTIONS="--no-same-owner -C {S}/out" tar xf a.tar',
        "cd {S} && VERSION_CONTROL=numbered cp -b x y",
        "cd {S} && SIMPLE_BACKUP_SUFFIX=.bak cp -b x y",
        "cd {S} && gcp -b --suffix=.bak x y",
        "cd {S} && gmv --suffix=.bak x y",
        "cd {S} && RSYNC_RSH=ssh rsync -a old/ new/",
        "cd {S} && rsync -a -e ssh old/ new/",
        "cd {S} && env UNZIP=-q timeout 5 unzip -o z.zip",
        "cd {S} && nice -n 10 cp x y",
        "cd {S} && env A=1 zip -m a.zip x",
        "command -v unzip",
        'UNZIP="-d ~"; echo "$UNZIP"',  # set, and no program that reads it
        "cd {S} && TAR_OPTIONS=-P ls",
    ],
)
def test_an_ordinary_option_from_the_environment_passes(vault: Path, scratch: Path, form: str) -> None:
    (scratch / "old").mkdir()
    (scratch / "x").write_text("x\n")
    assert _bash(vault, form.format(S=scratch)) is None


@pytest.mark.parametrize(
    ("name", "args", "env", "trees", "files"),
    [
        ("unzip", ["-o", "z.zip"], {"UNZIP": ["-d /a"]}, ["/a"], []),
        ("unzip", ["-o", "z.zip"], {"UNZIP": ["-q"], "UNZIPOPT": ["-d /b"]}, [".", "/b"], []),  # the first one set
        ("unzip", ["z.zip"], {"UNZIP": ["-d /a", "-d /b"]}, ["/a", "/b"], []),  # each value it can hold
        ("unzip", ["z.zip"], {"UNZIP": ["-:"]}, [".", EVERYWHERE], []),
        ("unzip", ["z.zip"], {"TAR_OPTIONS": ["-C /a"]}, ["."], []),  # another program's
        ("gtar", ["xf", "a.tar"], {"TAR_OPTIONS": ["-C /a"]}, ["/a"], []),
        ("gtar", ["-xf", "a.tar", "-C", "b"], {"TAR_OPTIONS": ["-C /a"]}, ["/a", "/a/b"], []),
        ("zip", ["a.zip", "x"], {"ZIPOPT": ["-b /t"]}, [], ["a.zip", "/t/.tmpXXXXXX"]),
        ("cp", ["-b", "x", "/d/y"], {"SIMPLE_BACKUP_SUFFIX": ["rc"]}, [], ["/d/y", "/d/y/x", "/d/yrc", "/d/y/xrc"]),
        ("cp", ["x", "/d/y"], {"SIMPLE_BACKUP_SUFFIX": ["rc"]}, [], ["/d/y", "/d/y/x"]),  # no backup asked for
    ],
)
def test_copy_writes_reads_the_environment(
    name: str, args: list[str], env: dict[str, list[str]], trees: list[str], files: list[str]
) -> None:
    found = copy_writes(name, args, env=env)
    assert found is not None
    assert (found.trees, found.files) == (trees, files)
