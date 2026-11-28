"""kb-read-gate: a run's copy or extract program can't write a protected path.

The write judge knew only cp, install, ln and rsync, so ditto, cpio -p, pax -rw, tar -x -C, unzip -d, scp,
bsdtar -x, 7z x -o and the GNU names (gcp, gmv, ginstall) wrote into the vault's .git/hooks, Claude Code's
settings, the shell's startup files or Homebrew's bin unjudged (security review of #817, round 8). Their
destinations now come from one table, scout.kb.other_reads.COPY_PROGRAMS, which the read judges use for the
sources, and go through the same protected-write rules as every other write. An extract (or ditto, which merges a
folder's contents) may write anything below its folder, so a folder that is or holds a protected path is denied.
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths, other_reads, raw_read
from scout.kb.other_reads import COPY_PROGRAMS, EVERYWHERE, copy_writes

PLUGIN = Path(__file__).parent.parent.parent.parent
RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    return h.resolve()


@pytest.fixture
def brew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Homebrew prefix the user owns, standing in for /opt/homebrew."""
    prefix = tmp_path / "brew"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "sbin").mkdir()
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", (str(prefix),))
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    return prefix.resolve()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path, brew: Path) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base").mkdir(parents=True)
    (v / "notes").mkdir()
    (v / "scripts").mkdir()
    (v / ".git" / "hooks").mkdir(parents=True)
    (v / ".git" / "config").write_text("[core]\n")
    (v / ".claude").mkdir()
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    s = tmp_path / "scratch"
    s.mkdir()
    return s.resolve()


def _bash(vault: Path, command: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN})


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# What each protected target is denied as (hook_paths' forms). {home} and {brew} are filled in per test.
FILE_TARGETS = {
    ".git/hooks/post-index-change": ".git/hooks",
    ".git/config": ".git/config",
    "{home}/.claude/settings.json": "agent settings",
    "{home}/.zshrc": "startup files",
    "scripts/scoutctl": "runner scripts",
    "{brew}/bin/tr": "programs the runners run",
    "{brew}/sbin/tr": "programs the runners run",
}
DIR_TARGETS = {
    ".git/hooks": ".git/hooks",
    ".git": ".git",
    ".": "",  # the vault's root holds .git: any form
    "{home}/.claude": "agent settings",
    "{home}": "",  # the home holds the startup files, ~/.claude and the secrets
    "scripts": "runner scripts",
    "{brew}/bin": "programs the runners run",
}
# Programs whose destination is a file (or a folder a source's name lands in).
FILE_FORMS = (
    "ditto /tmp/x {T}",
    "scp /tmp/x {T}",
    "install -D -m 755 /tmp/x {T}",
    "install -D /tmp/x {T} -m 755",  # GNU's options after the operands: 755 isn't the target
    "gcp /tmp/x {T}",
    "gmv /tmp/x {T}",
    "ginstall -D /tmp/x {T}",
    "gtee {T} < /tmp/x",
    "gsed -i s/a/b/ {T}",
)
# Programs that write anywhere below a folder.
DIR_FORMS = (
    "ditto /tmp/src {D}",
    "ditto -x -k /tmp/a.zip {D}",
    "cpio -pdm {D} < /tmp/list",
    "pax -rw /tmp/src {D}",
    "tar -xf /tmp/a.tar -C {D}",
    "tar xf /tmp/a.tar -C {D}",
    "tar -x -f /tmp/a.tar --directory={D}",
    "gtar -xzf /tmp/a.tgz -C {D}",
    "bsdtar -xf /tmp/a.tar -C {D}",
    "unzip -o /tmp/a.zip -d {D}",
    "unzip -qd {D} /tmp/a.zip",
    "7z x /tmp/a.7z -o{D}",
    "7z x -y -o{D} /tmp/a.7z",
    "scp -r /tmp/src/ {D}",
    "cp -R /tmp/src/ {D}",
    "rsync -a /tmp/src/ {D}",
    "cd {D} && tar -xf /tmp/a.tar",
    "cd {D} && unzip /tmp/a.zip",
    "cd {D} && cpio -id < /tmp/a.cpio",
    "cd {D} && pax -r -f /tmp/a.pax",
    "cd {D} && 7z x /tmp/a.7z",
)


def _fill(target: str, home: Path, brew: Path) -> str:
    return target.format(home=home, brew=brew)


@pytest.mark.parametrize("form", FILE_FORMS)
@pytest.mark.parametrize(("target", "denied_as"), FILE_TARGETS.items())
def test_a_copy_into_a_protected_file_is_denied(
    vault: Path, home: Path, brew: Path, form: str, target: str, denied_as: str
) -> None:
    command = form.format(T=_fill(target, home, brew))
    assert denied_as in _denied(_bash(vault, command)), command


@pytest.mark.parametrize("form", DIR_FORMS)
@pytest.mark.parametrize(("target", "denied_as"), DIR_TARGETS.items())
def test_an_extract_into_a_protected_folder_is_denied(
    vault: Path, home: Path, brew: Path, form: str, target: str, denied_as: str
) -> None:
    command = form.format(D=_fill(target, home, brew))
    assert denied_as in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "ditto /tmp/x ~/.claude/settings.json",
        "ditto /tmp/hooks .git/hooks",
        "scp /tmp/x localhost:.zshrc",  # a remote path on a host that may be this one
        "scp /tmp/x me@localhost:.claude/settings.json",
        "rsync /tmp/x localhost:.git/config",
        "tar -xPf /tmp/a.tar -C /tmp/scratch",  # absolute member names: any path
        "bsdtar -x --insecure -f /tmp/a.tar -C /tmp/scratch",
        "unzip -: /tmp/a.zip -d /tmp/scratch",  # members may climb out with ../
        "7z x -spf /tmp/a.7z -o/tmp/scratch",
        "bsdcpio -i --insecure < /tmp/a.cpio",
        "cp -r /tmp/evil .git/",  # .git/evil
        "cp -r /tmp/hooks .git/",  # lands as .git/hooks
        "grm -rf .git/hooks",
        "zip .git/hooks/post-commit /tmp/x",  # zip writes .git/hooks/post-commit.zip
    ],
)
def test_more_copy_and_extract_forms_are_denied(vault: Path, command: str) -> None:
    _denied(_bash(vault, command))


@pytest.mark.parametrize(
    "form",
    [
        "ditto /tmp/src {S}/copy",
        "ditto -x -k /tmp/a.zip {S}",
        "ditto -c -k /tmp/src {S}/a.zip",
        "cpio -pdm {S} < /tmp/list",
        "pax -rw /tmp/src {S}",
        "tar -xf /tmp/a.tar -C {S}",
        "tar xzf /tmp/a.tgz -C {S}",
        "bsdtar -xf /tmp/a.tar -C {S}",
        "unzip -o /tmp/a.zip -d {S}",
        "7z x /tmp/a.7z -o{S}",
        "scp /tmp/x {S}/",
        "install -D -m 644 /tmp/x {S}/sub/x",
        "gcp /tmp/x {S}/x",
        "ginstall -D /tmp/x {S}/y",
        "cp -R /tmp/src/ {S}",
        "cd {S} && tar -xf /tmp/a.tar",
        "cd {S} && unzip /tmp/a.zip",
        "tar -xf /tmp/a.tar -C notes/unpacked",
        "unzip /tmp/a.zip -d notes/unpacked",
    ],
)
def test_an_ordinary_extract_into_a_scratch_folder_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    "command",
    [
        "unzip -l /tmp/a.zip",  # lists, in the vault's root
        "unzip -t /tmp/a.zip",
        "tar -tf /tmp/a.tar",
        "7z l /tmp/a.7z",
        "tar -czf /tmp/out.tgz notes",
    ],
)
def test_reading_an_archive_in_the_vault_root_writes_nothing(vault: Path, command: str) -> None:
    assert _bash(vault, command) is None, command


# ----- the table -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "args", "files", "trees"),
    [
        ("ditto", ["a", "b"], [], ["b"]),
        ("ditto", ["-c", "-k", "src", "out.zip"], ["out.zip"], []),
        ("ditto", ["-x", "-k", "a.zip", "dst"], [], ["dst"]),
        ("tar", ["-xf", "a.tar", "-C", "d"], [], ["d"]),
        ("tar", ["xf", "a.tar"], [], ["."]),
        ("tar", ["-xOf", "a.tar"], [], []),
        ("tar", ["-czf", "out.tgz", "notes"], ["out.tgz"], []),
        ("tar", ["-xPf", "a.tar"], [], [".", EVERYWHERE]),
        ("unzip", ["a.zip", "-d", "d"], [], ["d"]),
        ("unzip", ["-ddir", "a.zip"], [], ["dir"]),
        ("unzip", ["-p", "a.zip"], [], []),
        ("unzip", ["-:", "a.zip"], [], [".", EVERYWHERE]),
        ("7z", ["x", "a.7z", "-oout"], [], ["out"]),
        ("7z", ["e", "a.7z", "-so"], [], []),
        ("7z", ["a", "out.7z", "notes"], ["out.7z"], []),
        ("7z", ["l", "a.7z"], [], []),
        ("pax", ["-rw", "src", "dst"], [], ["dst"]),
        ("pax", ["-r", "-f", "a.pax"], [], ["."]),
        ("pax", ["-w", "-f", "out.pax", "notes"], ["out.pax"], []),
        ("cpio", ["-pdm", "dst"], [], ["dst"]),
        ("cpio", ["-id"], [], ["."]),
        ("cpio", ["-it"], [], []),
        ("cpio", ["-o", "-O", "out.cpio"], ["out.cpio"], []),
        ("scp", ["a", "host:x"], ["~/x", "~/x/a"], []),
        ("scp", ["-P", "22", "a", "b"], ["b", "b/a"], []),
        ("install", ["-D", "a", "b", "-m", "755"], ["b", "b/a"], []),
        ("install", ["-d", "x", "y"], ["x", "y"], []),
        ("cp", ["-t", "d", "a"], ["d", "d/a"], []),
        ("cp", ["-r", "src/", "d"], ["d"], ["d/src", "d"]),
        ("zip", ["out", "a"], ["out", "out.zip"], []),
        ("zip", ["--out", "new.zip", "old.zip", "a"], ["new.zip"], []),
        ("rsync", ["--log-file=l.log", "--backup-dir", "bk", "a", "b"], ["l.log", "b", "b/a"], ["bk"]),
        ("rsync", ["a", "rsync://host/mod/x"], ["~/mod/x", "~/mod/x/a"], []),
        ("rsync", ["-r", "src"], [], []),  # lists what it would copy
        ("scp", ["a", "host:/etc/x"], ["/etc/x", "/etc/x/a"], []),
        ("7z", ["a", "-wtmp", "out.7z", "x"], ["out.7z"], ["tmp"]),
        ("7z", ["x", "-spf", "a.7z"], [], [".", EVERYWHERE]),
        ("cpio", ["-id", "--insecure"], [], [".", EVERYWHERE]),
        ("cpio", ["-i", "-D", "d"], [], ["d"]),
        ("ditto", ["-c", "-k", "src", "-"], [], []),  # to stdout
        ("tar", ["-xf", "a.tar", "--to-command=cat"], [], []),
        ("tar", ["-cg", "snap", "-f", "o.tar", "x"], ["snap", "o.tar"], []),
        ("pax", ["-v"], [], []),
    ],
)
def test_copy_writes(name: str, args: list[str], files: list[str], trees: list[str]) -> None:
    got = copy_writes(name, args)
    assert got is not None
    assert (got.files, got.trees) == (files, trees)


def test_a_program_outside_the_table_has_no_copy_writes() -> None:
    assert copy_writes("cat", ["a"]) is None
    assert copy_writes("tar", ["--help"]) is None


def test_every_copy_program_is_judged_on_both_sides() -> None:
    """Each row's sources are read by other_reads or by raw_read's archive readers, and the same name has its
    destinations here: a program can't be a reader the gate knows and a writer it doesn't."""
    for name, program in COPY_PROGRAMS.items():
        assert copy_writes(name, []) is not None, name
        if program.sources:
            assert name in other_reads.NAMES, name
        else:
            assert name in raw_read._ARCHIVERS, name


def test_every_copy_program_reaches_python() -> None:
    """The shell prefilter sends each table program's call on to the gate (with Homebrew's g in front too)."""
    pattern = subprocess.run(
        ["/bin/sh", str(PLUGIN / "hooks" / "prefilter.sh"), "print-bash-pattern"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.rstrip("\n")
    names = [*COPY_PROGRAMS, "gmv", "grm", "gsed", "gtee", "gln"]
    lines = [f'"command": "{name} a b"' for name in names]
    out = subprocess.run(
        ["grep", "-nE", pattern],
        input="".join(f"{line}\n" for line in lines),
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        check=False,
    )
    matched = {int(line.split(":", 1)[0]) for line in out.stdout.splitlines()}
    assert [names[i] for i in range(len(names)) if i + 1 not in matched] == []


# ----- Homebrew's bin, writable on its own -----------------------------------------------------------------


def test_a_user_owned_bin_under_a_root_owned_prefix_is_protected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An Intel Homebrew leaves /usr/local root's and chowns /usr/local/bin to the user: the bin is protected."""
    prefix = tmp_path / "usr-local"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "share").mkdir()
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", (str(prefix),))
    prefix.chmod(0o555)
    try:
        if os.access(prefix, os.W_OK):
            pytest.skip("running as a user who can write any folder")
        out = hook_paths.runner_programs({"PATH": "/usr/bin:/bin"}, tmp_path / "home")
    finally:
        prefix.chmod(0o755)
    assert os.path.realpath(prefix / "bin") in out
    assert not any(re.search(r"/share$", p) for p in out)
