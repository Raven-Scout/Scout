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
from scout.kb.copy_options import KNOWN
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
        ("rsync", ["--log-file=l.log", "--backup-dir", "bk", "a", "b"], ["l.log", "b", "b/a"], ["bk", "b/bk", "./bk"]),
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


@pytest.mark.parametrize(
    ("name", "args", "prefixes"),
    [
        ("split", ["-a1", "-l1", "x", "~/.zshr"], ["~/.zshr"]),
        ("split", ["-l100", "x"], ["x"]),
        ("gsplit", ["-n1", "--filter=cat > y", "x"], ["x"]),  # the filter is a command of its own; $FILE is x…
        ("csplit", ["-f", "p", "x", "2"], ["p"]),
        ("csplit", ["x", "2"], ["xx"]),
    ],
)
def test_split_writes_names_that_start_with_its_prefix(name: str, args: list[str], prefixes: list[str]) -> None:
    got = copy_writes(name, args)
    assert got is not None
    assert (got.files, got.trees, got.stems) == ([], [], prefixes)


@pytest.mark.parametrize("flag", ["--help", "--version"])
def test_help_or_version_doesnt_turn_the_judging_off(flag: str) -> None:
    """bsdcpio copies whatever --help or --version says (review of #842, F3)."""
    got = copy_writes("cpio", ["-pdm", "d", flag])
    assert got is not None and got.trees == ["d"]
    assert other_reads.other_reads("cpio", ["-o", flag]) is not None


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


# ----- review of #842 --------------------------------------------------------------------------------------


@pytest.fixture
def clones(home: Path) -> Path:
    """~/.scout-worktrees with a clone (a .git folder) and a linked worktree (a .git file)."""
    root = home / ".scout-worktrees"
    (root / "repo" / ".git" / "hooks").mkdir(parents=True)
    (root / "linked").mkdir()
    (root / "linked" / ".git").write_text("gitdir: ../repo/.git/worktrees/linked\n")
    return root


@pytest.mark.parametrize(
    "form",
    [
        "tar -xf /tmp/a.tar -C {W}/repo/.git/hooks",
        "7z x -o{W}/repo/.git/hooks /tmp/a.7z",
        "pax -rw /tmp/src {W}/repo/.git/hooks",
        "cd {W}/repo/.git/hooks && tar -xf /tmp/a.tar",
        "unzip -o /tmp/a.zip -d {W}/repo",
        "ditto /tmp/src {W}/repo",
        "tar -xf /tmp/a.tar -C {W}",  # a child holds a .git
        "tar -xf /tmp/a.tar -C {W}/linked",  # a .git file is a repository too
        "cp -R /tmp/src/ {W}/repo",
        "tar -xf /tmp/a.tar -C {W}/repo/.git/new",  # inside a .git, even a folder not made yet
    ],
)
def test_an_extract_into_any_repository_is_denied(vault: Path, clones: Path, form: str) -> None:
    """A clone's or the engine checkout's hooks run too: an extract into a folder inside, holding, or one level
    above a .git is denied (review of #842, F1)."""
    assert ".git" in _denied(_bash(vault, form.format(W=clones)))


def test_without_a_gate_an_extract_below_a_git_folder_is_still_named() -> None:
    from scout.kb.live_run import run_escape

    assert run_escape("tar -xf /tmp/a.tar -C x/.git/hooks") == ".git/hooks"
    assert run_escape("unzip /tmp/a.zip -d x/.git/") == ".git/hooks"


def test_a_folder_too_big_to_look_through_is_refused(
    vault: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(hook_paths, "MAX_TREE_ENTRIES", 3)
    for n in range(4):
        (scratch / f"f{n}").write_text("")
    assert hook_paths.TOO_MANY in _denied(_bash(vault, f"tar -xf /tmp/a.tar -C {scratch}"))


@pytest.mark.parametrize(
    ("form", "denied_as"),
    [
        ("split -a1 -l1 /tmp/x {home}/.zshr", "startup files"),  # its third chunk is ~/.zshrc
        ("split -l1 /tmp/x .git/hooks/pre-commi", ".git/hooks"),
        ("csplit -f {home}/.zshr /tmp/x 2", "startup files"),
        ("gcsplit --prefix={home}/.bash_profil /tmp/x 2", "startup files"),
        ("gsplit -n1 --filter='cat > {home}/.zshrc' /tmp/x", "startup files"),
        ("split -l1 /tmp/x scripts/scout-l", "runner scripts"),  # scripts/scout-lock.sh
        ("split -l1 /tmp/x scripts/", "runner scripts"),  # names in scripts/, which hold the runners
        ("cd {home} && split -a1 -l1 /tmp/x .zshr", "startup files"),
    ],
)
def test_a_split_prefix_that_can_complete_a_protected_name_is_denied(
    vault: Path, home: Path, form: str, denied_as: str
) -> None:
    """split writes PREFIX plus a suffix, so a prefix of a protected file's name can write it (F2)."""
    assert denied_as in _denied(_bash(vault, form.format(home=home)))


@pytest.mark.parametrize(
    "form",
    [
        "split -l100 /tmp/x {S}/part",
        "split -l100 /tmp/x notes/part-",
        "split -b 1m /tmp/x",  # xaa, xab… in the vault's root
        "csplit -f {S}/p /tmp/x 2",
        "gsplit -n2 --filter='wc -c' /tmp/x",
    ],
)
def test_an_ordinary_split_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    "form",
    [
        "echo .zshrc | cpio -pdm {home} --help",
        "cpio -pdm {home}/.claude --version < /tmp/list",
        "tar --version -xf /tmp/a.tar -C .git/hooks",
    ],
)
def test_help_or_version_is_no_way_round(vault: Path, home: Path, form: str) -> None:
    """F3: bsdcpio copies whatever --help says, so a copy program's call is judged with it too."""
    _denied(_bash(vault, form.format(home=home)))


# ----- review of #842, round 2 -----------------------------------------------------------------------------


@pytest.fixture
def code(tmp_path: Path) -> Path:
    """A folder of checkouts outside the vault and the worktrees: ``code/repo`` is a repository, ``code/link`` a
    symlink to it."""
    root = tmp_path / "code"
    (root / "repo" / ".git" / "hooks").mkdir(parents=True)
    (root / "repo" / ".git" / "config").write_text("[core]\n")
    (root / "link").symlink_to(root / "repo")
    return root.resolve()


@pytest.mark.parametrize(
    "form",
    [
        "tar -xf /tmp/a.tar --dir={W}/repo/.git/hooks",  # --dir is --directory (B1)
        "cd {S} && tar -xf /tmp/a.tar --dir={home}",
        "tar -xf /tmp/a.tar --dir {W}/repo",
        "tar --ext --fi=/tmp/a.tar --direc={home}",
        "gsplit -l1 --filt='cat > {home}/.zshrc' /tmp/x",  # --filt is --filter
        "gsplit -l1 --f='cat > {home}/.zshrc' /tmp/x",
        "gcsplit --pre={home}/.zsh --suffix-format='rc%.0d' /tmp/x 2",  # --pre is --prefix
        "gcsplit --p={home}/.zsh --suf='rc%.0d' /tmp/x 2",
        "cpio -i --dir={home} < /tmp/a.cpio",
        "echo .zshrc | cpio --pass {home}",
        "tar -x --fil=/tmp/a.tar -C {S}",  # --file or --files-from: ambiguous, the gate fails closed
        "gcsplit -f {home}/.claude --suffix-format=/settings.json%.0d /tmp/x 2",  # a suffix with a /
    ],
)
def test_an_abbreviated_long_option_is_the_option_it_stands_for(
    vault: Path, home: Path, clones: Path, scratch: Path, form: str
) -> None:
    _denied(_bash(vault, form.format(W=clones, home=home, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "tar -xf /tmp/a.tar --dir={S}",
        "tar --extract --file=/tmp/a.tar --directory={S}",
        "cpio -i --dir={S} < /tmp/a.cpio",
        "gsplit -l1 --filt='wc -c' /tmp/x",
        "cd {S} && gsplit -n2 --filter='gzip > $FILE.gz' /tmp/x",  # split sets $FILE: the chunk's name
        "gcsplit --pre={S}/p /tmp/x 2",
    ],
)
def test_an_abbreviated_long_option_into_a_scratch_folder_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    "form",
    [
        "split -a1 -l1 /tmp/x {C}/repo/.git/hooks/pre-commi",  # its 20th chunk is pre-commit (B2)
        "split -a1 -l1 /tmp/x {C}/repo/.git/confi",
        "csplit -f {C}/repo/.git/hooks/pre-commi /tmp/x 2",
        "cd {C}/repo/.git/hooks && split -l1 /tmp/x",
        "split -a1 -l1 /tmp/x {C}/link/.git/hooks/pre-commi",  # through a symlink
        "split -a1 -l1 /tmp/x {C}/repo/.GIT/hooks/pre-commi",
        "split -a1 -l1 /tmp/x {C}/new/.gi",  # .gi and a t make a .git file: a pointer to another git dir
        "cd {home} && gsplit -a1 -l1 --filter='cat > $FILE' /tmp/x .zshr",
        "cp /tmp/x {C}/repo/.GIT/hooks/pre-commit",  # the .git spelling, in any case
    ],
)
def test_a_split_into_another_repositorys_git_dir_is_denied(vault: Path, home: Path, code: Path, form: str) -> None:
    _denied(_bash(vault, form.format(C=code, home=home)))


@pytest.mark.parametrize(
    "form",
    [
        "mkdir {C}/repo/n && tar -xf /tmp/a.tar -C {C}/repo/n/..",  # B3: n/.. is the repository
        "mkdir {C}/repo/n && unzip /tmp/a.zip -d {C}/repo/n/..",
        "mkdir {C}/repo/n && 7z x /tmp/a.7z -o{C}/repo/n/..",
        "mkdir -p {C}/repo/n && cd {C}/repo/n/.. && tar -xf /tmp/a.tar",
        "mkdir {C}/n && tar -xf /tmp/a.tar -C {C}/n/..",  # n/.. holds the repository
    ],
)
def test_a_folder_named_through_dot_dot_is_judged_where_it_lands(vault: Path, code: Path, form: str) -> None:
    assert ".git" in _denied(_bash(vault, form.format(C=code)))


def test_split_names_in_a_git_folder_are_named_without_a_gate() -> None:
    from scout.kb.live_run import run_escape

    assert run_escape("split -a1 -l1 /tmp/x r/.GIT/hooks/pre-commi") == ".git/hooks"
    assert run_escape("cp /tmp/x r/.GIT/hooks/pre-commit") == ".git/hooks"


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["--dir=d"], [("--directory", "d")]),
        (["--dir", "d"], [("--directory", "d")]),
        (["--fil=a"], [(other_reads.AMBIGUOUS, "a")]),
        (["--exclude-vcs"], [("--exclude-vcs", None)]),  # an option the table leaves out is read as written
        (["--directory=d"], [("--directory", "d")]),
    ],
)
def test_long_options_are_read_as_getopt_long_reads_them(args: list[str], expected: list[tuple[str, str]]) -> None:
    assert other_reads._events(args, other_reads._TAR_VALUES, other_reads._LONGS["tar"]) == expected


# ----- review of #842, round 3 -----------------------------------------------------------------------------


def test_every_real_option_is_read_as_itself() -> None:
    """A program's own option is never read as an abbreviation of another (tar --checkpoint isn't
    --checkpoint-action, rsync --group isn't --groupmap; round 3, blocker 1): abbreviations are matched against
    every option the program has (scout.kb.copy_options)."""
    for kind, known in KNOWN.items():
        table = other_reads._LONGS.get(kind, frozenset())
        assert [o for o in known.longs if other_reads._long(o, table) != o] == [], kind


def test_every_option_that_takes_a_value_is_in_the_value_table() -> None:
    """Each option a program takes a value for, and each that names a file it writes, is read with its value, so the
    value is never taken for an operand (a destination). Round 4."""
    for kind, known in KNOWN.items():
        values = other_reads._VALUES_OF[kind]
        assert sorted(known.values() - values) == [], kind
        assert sorted(o for o in known.written if o not in values) == [], kind


@pytest.mark.parametrize(
    "form",
    [
        # 1: real exact options, not abbreviations
        "gtar --checkpoint -x -f /tmp/a.tar -C {home}",
        "gtar -x --checkpoint --directory={C}/repo/.git/hooks -f /tmp/a.tar",
        "bsdtar -x --unlink -f /tmp/a.tar -C {home}",
        "rsync -r --group /tmp/s/ {C}/repo/",
        "rsync -r --partial /tmp/s/.git {C}/repo/",
        "rsync -r --del /tmp/s/ {C}/repo/",
        # 2: $FILE is filled in only where it starts a word
        "gsplit -a1 -l1 --filter='cat > {home}/.zsh$FILE' /tmp/r",
        "gsplit -a1 -l1 --filter='cat > {home}/.zsh${{FILE}}' /tmp/r",
        "gsplit -a1 -l1 --filter='tee {home}/.zsh$FILE' /tmp/r",
        "gsplit -a1 -l1 --filter='sh -c \"cat > {home}/.zsh$FILE\"' /tmp/r",
        "gsplit -a1 -l1 --filter='cd {home} && cat > $FILE' /tmp/x .zshr",
        # 3: a `--` that is an option's value ends nothing
        "tar -x --exclude -- --ab -f /tmp/abs.tar",
        "tar -x -f -- --ab",
        # 4: an empty prefix name and a format that spells .git
        "cd {C}/repo && gcsplit -f '' -b '.git%.0d' /tmp/x 2",
        "gcsplit -f {C}/sub/ -b '.git%.0d' /tmp/x 2",
        "gcsplit --prefix={C}/sub/ --suffix-format='.GIT%.0d' /tmp/x 2",
        "gcsplit -f {C}/sub/.gi -b 't%.0d' /tmp/x 2",
        # 5: bsdtar's --cd is -C
        "cd {S} && tar -xf /tmp/a.tar --cd {home}",
        "tar -xf /tmp/a.tar --cd={C}/repo/.git/hooks",
        # older gaps, table rows
        "zip /tmp/a.zip /tmp/x --output-file {home}/.zshrc",
        "zip --output {home}/.zshrc /tmp/a.zip /tmp/x",
        "zip -lf {home}/.zshrc /tmp/a.zip /tmp/x",
        "zip --logfile-path={home}/.zshrc /tmp/a.zip /tmp/x",
        "zip --temp-path /tmp/t {home}/.zshrc /tmp/x",
        "echo pre-commit | cpio --owner me -p {C}/repo/.git/hooks",
        "ditto /tmp/st {C}/repo/.git/hooks --keepBinariesList /tmp/kb.txt",
        "ditto --outBom {home}/.zshrc /tmp/a {S}/b",
        "gtar -x -f /tmp/a.tar --one-top-level={C}/repo/.git/hooks",
        "cp /tmp/x {C}/wt/.git",  # a worktree's pointer to its git dir
        "cp /tmp/x {C}/repo/.GIT",
    ],
)
def test_round_three_forms_are_denied(vault: Path, home: Path, code: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, C=code, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "rsync -r --group /tmp/s/ {S}/",
        "gtar --checkpoint -xf /tmp/a.tar -C {S}",
        "tar -xf /tmp/a.tar --cd {S}",
        "zip {S}/a.zip /tmp/x --output-file {S}/b.zip",
        "zip -lf {S}/zip.log {S}/a.zip /tmp/x",
        "ditto /tmp/st {S}/d --keepBinariesList /tmp/kb.txt",
        "gtar -xf /tmp/a.tar -C {S} --one-top-level=out",
        "cd {S} && gsplit -l1 --filter='gzip > \"$FILE\".gz' /tmp/x",
        "gcsplit -f {S}/p -b '%02d.txt' /tmp/x 2",
    ],
)
def test_round_three_ordinary_forms_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


# ----- review of #842, round 4 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1: an option the program doesn't have, or a letter its implementations read differently, fails closed
        "tar -x --frobnicate -f /tmp/a.tar -C {S}",
        "cp -Q /tmp/x {S}/y",
        "rsync -a --no-such-option /tmp/s/ {S}/",
        "tar -cLf /tmp/o.tar notes",  # -L: a tape length to GNU tar, follow links to bsdtar
        "cpio -p --frob {S} < /tmp/list",
        "unzip -#q /tmp/a.zip -d {S}",
        "7z x -qq /tmp/a.7z -o{S}",
        "zip -Q9 {S}/a.zip /tmp/x",
        "pax -rw --long /tmp/s {S}",
        # A: ditto writes its binaries list
        "ditto /tmp/st {S}/d --keepBinariesList {home}/.zshrc",
        # B: $FILE only in a simple filter
        "gsplit -a1 -l1 --filter='c\\d {home} && cat > $FILE' /tmp/x .zshr",
        "gsplit -a1 -l1 --filter='\"c\"d {home}; cat > $FILE' /tmp/x .zshr",
        'gsplit -a1 -l1 --filter=\'eval "c""d {home}"; cat > $FILE\' /tmp/x .zshr',
        "gsplit -l1 --filter='FILE={home}/.zshrc; cat > $FILE' /tmp/x",
        "gsplit -l1 --filter='export FILE={home}/.zshrc && cat > $FILE' /tmp/x",
        "gsplit -l1 --filter='read FILE < /tmp/n; cat > $FILE' /tmp/x",
        "gsplit -l1 --filter='for FILE in {home}/.zshrc; do cat > $FILE; done' /tmp/x",
        "gsplit -l1 --filter='typeset FILE={home}/.zshrc; cat > $FILE' /tmp/x",
        # D: options that name a file the program writes
        "rsync -a --write-batch={home}/.zshrc /tmp/s/ {S}/",
        "rsync -a --only-write-batch={home}/.zshrc /tmp/s/ {S}/",
        "zip --logfile {home}/.zshrc {S}/a.zip /tmp/x",
        "zip --logfile-p={home}/.zshrc {S}/a.zip /tmp/x",
        "zip -lf={home}/.zshrc {S}/a.zip /tmp/x",
        "tar -cf {S}/o.tar --index-file={home}/.zshrc notes",
        "tar -cf {S}/o.tar --volno-file={home}/.zshrc notes",
        "zip -b {C}/repo/.git {S}/a.zip /tmp/x",  # the temp archive is written in -b's folder
        "zip --temp-path={C}/repo/.git/hooks {S}/a.zip /tmp/x",
        "rsync -a -T {C}/repo/.git /tmp/s/ {S}/",  # rsync's temp files too
        "rsync -a --temp-dir={home}/.git/hooks /tmp/s/ {S}/",
        # E: each -C moves from the one before it
        "tar -xf /tmp/a.tar -C {S} -C ../home",
        # a destination ending in .git/
        "cp /tmp/x {C}/repo/.git/",
        "cp /tmp/x {C}/repo/.git/objects/x",
    ],
)
def test_round_four_forms_are_denied(vault: Path, home: Path, code: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, C=code, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "rsync -a --delete /tmp/s/ {S}/",
        "rsync -avz --exclude=.git /tmp/s/ {S}/",
        "tar -czvf /tmp/o.tgz notes",
        "tar -x --xform s,a,b, -C {S} -f /tmp/a.tar",  # --xform takes a value: -C is still read
        "tar -xf /tmp/a.tar -C {S} -C sub",
        "cp -pR /tmp/s {S}/",
        "zip -r -q {S}/a.zip /tmp/s",
        "zip -b /tmp -r {S}/a.zip /tmp/s",  # -b: the temp folder, judged as one new file in it
        "rsync -a -T /tmp /tmp/s/ {S}/",  # even when /tmp holds a repository's checkout
        "zip -b {T} -r {S}/a.zip /tmp/s",
        "rsync -a --temp-dir={T} /tmp/s/ {S}/",
        "unzip -oq /tmp/a.zip -d {S}",
        "7z x -y -bd /tmp/a.7z -o{S}",
        "ditto -V /tmp/s {S}/d",
        "cd {S} && gsplit -l1 --filter='gzip > $FILE.gz' /tmp/x",
    ],
)
def test_round_four_ordinary_forms_pass(vault: Path, scratch: Path, tmp_path: Path, form: str) -> None:
    temp = tmp_path / "temp"  # a temp folder that holds a repository's checkout, as /tmp can
    (temp / "clone" / ".git").mkdir(parents=True)
    command = form.format(S=scratch, T=temp)
    assert _bash(vault, command) is None, command


def test_a_guessed_programs_unknown_option_does_not_fail_closed(vault: Path) -> None:
    # An unknown command word is judged as each program it may be (live_run._GUARDED): `-m` is its option, not cp's.
    assert copy_writes("cp", ["-m", "TMP_*"]).trees == [EVERYWHERE]
    assert copy_writes("cp", ["-m", "TMP_*"], guess=True).trees == []
    assert _bash(vault, "c=$(echo unset); $c -m 'TMP_*'") is None


# ----- review of #842, round 5 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1: bsdtar's -W NAME=VALUE is --NAME=VALUE
        "tar -xf /tmp/a.tar -W directory={home}",
        "tar -xf /tmp/a.tar -W cd={home}/.claude",
        "tar -xf /tmp/a.tar -Wdirectory={home}",
        "tar -xf /tmp/a.tar -W dir={home}",  # abbreviated, as bsdtar reads it
        "tar -xWf /tmp/a.tar",  # in a bundle: GNU's --verify or bsdtar's NAME=VALUE, so it fails closed
        # 2: macOS cp -S takes no value, so /tmp/src/ is a source
        "cp -RS /tmp/src/ {home}",
        # 3: bsdcpio's -f takes a pattern, so zz isn't the folder
        "echo .zshrc | cpio -p -f zz {home}",
        # 4: zip's options of more than one letter are whole words, and their values aren't the archive
        "zip -q -tt 12312099 {home}/.zshrc /tmp/x",
        "zip -q -TT true {home}/.zshrc /tmp/x",
        "zip -q -ds 10m {home}/.zshrc /tmp/x",
        "zip -q -db {home}/.zshrc /tmp/x",  # -db is one option, not -d and a -b taking the archive
        "zip -q -sp {home}/.zshrc /tmp/x",
        # zip has no --temp-dir (Info-ZIP 3.0 refuses it): an option it doesn't have
        "zip --temp-dir={C}/repo/.git {S}/a.zip /tmp/x",
        # rsync --daemon's modules, pid file and log come from its config
        "rsync --daemon",
        "rsync --daemon --config=/tmp/rsyncd.conf",
    ],
)
def test_round_five_forms_are_denied(vault: Path, home: Path, code: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, C=code, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "rsync -a --no-perms /tmp/s/ {S}/",
        "rsync -a --no-D --no-o --no-g /tmp/s/ {S}/",
        "rsync -a --no-times --no-motd /tmp/s/ {S}/",
        "rsync -am /tmp/s/ {S}/",
        "rsync -aI /tmp/s/ {S}/",
        "rsync -a --exclude .git notes/ {S}/n/",  # .git is --exclude's pattern, not a source
        "rsync -a notes/ {S}/n/ --exclude .git",
        "tar -xf /tmp/a.tar -W directory={S}",
        "zip -q -tt 12312099 {S}/a.zip /tmp/x",
        "zip -q -TT 'unzip -tqq' {S}/a.zip /tmp/x",
        "zip -q -dd -ds 10m {S}/a.zip /tmp/x",
        "zip -q -sp -sv {S}/a.zip /tmp/x",
    ],
)
def test_round_five_ordinary_forms_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("args", "files"),
    [
        (["-q", "-tt", "12312099", "out.zip", "x"], ["out.zip"]),
        (["-q", "-TT", "true", "out", "x"], ["out", "out.zip"]),
        (["-lf", "z.log", "-tt=12312099", "out.zip", "x"], ["out.zip", "z.log"]),
    ],
)
def test_zip_reads_its_long_letter_options_as_whole_words(args: list[str], files: list[str]) -> None:
    assert copy_writes("zip", args).files == files
    assert other_reads._zip(args).dests == files[:1]


def test_bsdtar_w_is_its_long_option() -> None:
    assert other_reads._tar_events(["-x", "-W", "directory=/d", "-Wcd=/e", "-W", "dir", "/g", "-f", "a.tar"]) == [
        ("-x", None), ("--directory", "/d"), ("--cd", "/e"), ("--directory", "/g"), ("-f", "a.tar"),
    ]  # fmt: skip
    assert copy_writes("tar", ["-xf", "a.tar", "-W", "directory=/d"]).trees == ["/d"]
    assert other_reads._tar_events(["-x", "--", "-W", "x"]) == [("-x", None), (None, "-W"), (None, "x")]


# ----- review of #842, round 6 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1: a -W that is another option's value stays that value (bsdtar archives the KB)
        "tar -czf /tmp/o.tgz --exclude -W knowledge-base",
        "tar -cf -W knowledge-base",
        "tar -c -f -W knowledge-base",
        "tar -czf /tmp/o.tgz --exclude=x -X -W knowledge-base",
        "tar -czf /tmp/o.tgz -T -W knowledge-base",
        # 2: a zip option's value is never read as an option, nor dropped
        "zip -q -n -tt {home}/.zshrc /tmp/x",
        "zip -q -P -tt {home}/.zshrc /tmp/x",
        "zip -q -n -TT {home}/.zshrc /tmp/x",
        "zip -q -n -dd {home}/.zshrc /tmp/x",
        "zip -q -n -sp {home}/.zshrc /tmp/x",
        "zip -q -P -lf {home}/.zshrc /tmp/x",
        "zip -qn -tt {home}/.zshrc /tmp/x",  # a bundle ending in a letter that takes a value
        "zip -q -n -x {home}/.zshrc /tmp/x",  # -x is -n's value, so it starts no pattern list
        "zip -q -r -n -tt /tmp/o.zip knowledge-base",
        # 3: cp --parents and rsync -R keep the source's path below the target
        "cd {S} && gcp --parents -t {home} .claude/settings.json",
        "cd {S} && gcp --par .claude/settings.json {home}",
        "cd {S} && rsync -R .claude/settings.json {home}/",
        "rsync -R {S}/./.claude/settings.json {home}/",  # upstream cuts the path at /./
        "cd {S} && rsync -aR .claude {home}/",
        # 4: a backup renames the replaced file to its name and the suffix
        "gcp -b --suffix=rc /tmp/x {home}/.zsh",
        "gcp --suffix=rc /tmp/x {home}/.zsh",  # a GNU suffix turns backups on
        "ginstall -b --suffix=rc /tmp/x {home}/.zsh",
        "rsync -b --suffix=rc /tmp/x {home}/.zsh",
        "gmv -b -S rc /tmp/x {home}/.zsh",
        "gmv /tmp/x {home}/.zsh --suffix=rc",
        "gln -sf --suffix=rc /tmp/x {home}/.zsh",
        # with no suffix given, GNU's comes from SIMPLE_BACKUP_SUFFIX, which the gate can't see
        "SIMPLE_BACKUP_SUFFIX=rc gcp -b /tmp/x {home}/.zsh",
        "export SIMPLE_BACKUP_SUFFIX=rc; gmv -b /tmp/x {S}/f",
        "gcp --backup=simple /tmp/x {S}/f",
        # rsync's relative --backup-dir and --partial-dir are below the destination folder
        "rsync -ab --backup-dir=.claude /tmp/s/ {home}/",
        "rsync -a --partial-dir .claude /tmp/s/ {home}/",
        # -T: the target is the copy
        "gcp -rT /tmp/d {home}/.claude",
        # 7z: after --, -oDIR is a name, so it extracts where it runs
        "cd {home} && 7z x /tmp/a.7z -- -o{S}",
    ],
)
def test_round_six_forms_are_denied(vault: Path, home: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "zip -q {S}/a.zip -- -tt",  # after --, -tt is a file to add
        "zip -q -n -tt {S}/a.zip /tmp/x",
        "zip -q -n .gz:.jpg -r {S}/a.zip /tmp/x -x '*.o'",
        "tar -czf {S}/o.tgz --exclude -W /tmp/src",
        "rsync -aR notes/ {S}/n/",
        "rsync -a --no-perms --no-R /tmp/s/ {S}/",
        "rsync -ab /tmp/s/ {S}/",
        "gcp --parents notes/a.md {S}/",
        "gcp -b --suffix=.bak /tmp/x {S}/f",
        "gmv -b --suffix=.bak /tmp/x {S}/f",
        "gcp -rT /tmp/d {S}/d",
        "7z x /tmp/a.7z -o{S} -- -x",
    ],
)
def test_round_six_ordinary_forms_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


# Every option that takes a value, given a word that looks like an option: the value is that word, and nothing
# before option parsing drops or rewrites it (review of #842, round 6).
_OPTION_WORDS = ("-tt", "-TT", "-lf", "-x", "-dd", "--", "-W", "-Wdirectory=/w", "--exclude")


_ZIP_VALUE_FLAGS = other_reads._ZIP_VALUES | other_reads._ZIP_MULTI_VALUES
_ZIP_VALUE_FLAGS -= {*other_reads._ZIP_OUT, *other_reads._ZIP_LISTS}


@pytest.mark.parametrize("flag", sorted(_ZIP_VALUE_FLAGS))
def test_a_zip_options_value_is_never_an_option(flag: str) -> None:
    for word in _OPTION_WORDS:
        args = ["-q", flag, word, "/h/.zshrc", "/tmp/x"]
        assert "/h/.zshrc" in copy_writes("zip", args).files, args
        assert other_reads._zip(args).dests == ["/h/.zshrc"], args


@pytest.mark.parametrize("flag", sorted(other_reads._TAR_VALUES))
def test_a_tar_options_value_is_never_an_option(flag: str) -> None:
    for word in _OPTION_WORDS:
        args = ["-c", flag, word, "/h/kb"]
        assert ("/h/kb", "covers") in other_reads._tar(args).reads, args


@pytest.mark.parametrize(
    ("args", "trees"),
    [
        (["-R", "a/b", "/d"], []),
        (["-R", "/x/./a/b", "/d"], []),
        (["-aR", "/x/./a", "/d"], ["/d/x/a", "/d/a"]),
        (["-aR", "--no-R", "a/", "/d"], ["/d/a", "/d"]),
    ],
)
def test_rsync_relative_keeps_the_path(args: list[str], trees: list[str]) -> None:
    writes = copy_writes("rsync", args)
    assert writes.trees == trees
    if not trees:
        assert writes.files[1:] == [f"/d/{p}" for p in other_reads._relative("rsync", args[1])]


def test_rsyncs_no_options_are_its_own() -> None:
    assert not other_reads._unknown_option("rsync", ["-a", "--no-perms", "--no-R", "--no-motd", "x/", "y/"])
    assert other_reads._unknown_option("rsync", ["-a", "--no-archive", "x/", "y/"])


# ----- review of #842, round 7 -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1: a -x/-i with its pattern in its own word starts no list, so the archive is the next word
        "zip -q -xnope /tmp/o.zip knowledge-base/x.md",
        "zip -q -x=nope /tmp/o.zip knowledge-base/x.md",
        "zip -q --exclude=nope /tmp/o.zip knowledge-base/x.md",
        "zip -q -inope /tmp/o.zip knowledge-base/x.md",
        "zip -q --include=x.md /tmp/o.zip knowledge-base/x.md",
        "zip -q -x@/tmp/l /tmp/o.zip knowledge-base/x.md",
        "zip -qrxnope /tmp/o.zip knowledge-base",
        "zip -q -xnope {home}/.zshrc /tmp/x",
        "zip -q -0 -xnope {home}/.zshenv /tmp/x",
        # 2: a lone @ ends a list; an option of two letters is matched inside a bundle
        "zip -q -x nope @ {home}/.zshrc /tmp/x",
        "zip -q -x nope @ /tmp/o.zip knowledge-base/x.md",
        "zip -qtt 12312099 {home}/.zshrc /tmp/x",
        "zip -rtt 12312099 {home}/.zshrc /tmp/x",
        "zip -0tt 12312099 {home}/.zshrc /tmp/x",
        "zip -q0tt 12312099 {home}/.zlogin /tmp/x",
        "zip -qTT true {home}/.zshrc /tmp/x",
        "zip -qlf {home}/.zshrc /tmp/o.zip /tmp/x",
        "zip -qds 1m {home}/.zshrc /tmp/x",
        # 3: --files-from's names, which the command doesn't show, land below the target
        "rsync --files-from=/tmp/list /tmp/src {home}/",
        "rsync -a --files-from /tmp/list /tmp/src {home}/",
        # nits: a relative --backup-dir beside a file destination; gtar's -W is --verify, so -C is its own
        "rsync -b --backup-dir=.claude /tmp/x {home}/f",
        "tar -xf /tmp/a.tar -W exclude -C {home} .zshrc",
    ],
)
def test_round_seven_forms_are_denied(vault: Path, home: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home)))


@pytest.mark.parametrize(
    "form",
    [
        "zip -q -x '*.o' @ {S}/o.zip /tmp/x",
        "zip -q -xnope {S}/o.zip /tmp/x",
        "zip -qtt 2024-01-01 {S}/o.zip /tmp/x",
        "zip -q {S}/o.zip /tmp/x -x '*.o' -x -weird",  # a lone -x takes the next word, whatever it is
        "rsync --files-from=/tmp/list /tmp/src {S}/",
        "tar -xf /tmp/a.tar -W exclude x -C {S}",
    ],
)
def test_round_seven_ordinary_forms_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize("flag", sorted(other_reads._ZIP_MULTI_VALUES))
@pytest.mark.parametrize("before", ["q", "r", "0", "qr"])
def test_a_zip_option_of_two_letters_is_read_inside_a_bundle(flag: str, before: str) -> None:
    args = [f"-{before}{flag[1:]}", "VALUE", "/h/.zshrc", "/tmp/x"]
    assert (flag, "VALUE") in other_reads._zip_parse(args)[0], args
    assert other_reads._zip(args).dests == ["/h/.zshrc"], args


@pytest.mark.parametrize(
    ("args", "plain"),
    [
        (["-xnope", "a.zip", "f"], ["a.zip", "f"]),
        (["--exclude=nope", "a.zip", "f"], ["a.zip", "f"]),
        (["-x", "nope", "@", "a.zip", "f"], ["a.zip", "f"]),
        (["-x", "nope", "a.zip", "f"], []),  # zip: "nothing to select from"
        (["-x", "-weird", "a.zip", "f"], []),
        (["-i", "f", "-q", "a.zip", "f"], ["a.zip", "f"]),
        (["a.zip", "f", "g", "-xf", "g"], ["a.zip", "f", "g", "g"]),  # a glued pattern starts no list
    ],
)
def test_zip_lists_end_where_zip_ends_them(args: list[str], plain: list[str]) -> None:
    """Checked against zip 3.0: which words it takes as the archive and files."""
    assert other_reads._zip_parse(args)[1] == plain


def test_a_write_the_gate_cant_place_says_so(vault: Path) -> None:
    """GNU's backup suffix with none given comes from SIMPLE_BACKUP_SUFFIX: the deny names that, not `.git`."""
    reason = _denied(_bash(vault, "gcp -b notes/a.md /tmp/"))
    assert "can't place" in reason and "SIMPLE_BACKUP_SUFFIX" in reason, reason


# ----- security review of #842: F4 (where a copy lands), F9 (remote spellings of this host) ------------------


@pytest.mark.parametrize(
    "form",
    [
        # --parents / -R: the source's own path lands below the target
        "cd /tmp/src && gcp --parents .claude/settings.json {home}",
        "gcp --parents /tmp/src/../../.claude/settings.json {home}",
        "rsync -R /tmp/src/./.claude/settings.json {home}",
        "rsync --relative /tmp/src/./.claude/settings.json {home}",
        "cd /tmp/src && rsync -aR .claude/settings.json {home}",
        # -T: the target is the copy itself
        "gcp -rT /tmp/src/.claude {home}/.claude",
        "gcp -r --no-target-directory /tmp/src/.claude {home}/.claude",
        # --files-from: the list names what lands below the target
        "rsync --files-from=/tmp/list /tmp/src {home}",
        "rsync -a --files-from /tmp/list /tmp/src {home}",
        # a backup renames what was there to its name + the suffix
        "gcp -b -S rc /tmp/x {home}/.zsh",
        "gcp --suffix=rc /tmp/x {home}/.zsh",  # GNU: a suffix alone turns backups on
        "gcp -b -S rc /tmp/.zsh {home}",
        "gmv -b -S rc /tmp/x {home}/.zsh",
        "gmv --backup --suffix rc /tmp/x {home}/.zsh",
        "ginstall -b -S rc /tmp/x {home}/.zsh",
        "install -b -B rc /tmp/x {home}/.zsh",
        "gln -b -S rc -s /tmp/x {home}/.zsh",
        "rsync -b --suffix=rc /tmp/x {home}/.zsh",
        "rsync -ab --suffix rc /tmp/s/.zsh {home}",
        "SIMPLE_BACKUP_SUFFIX=rc gcp -b /tmp/x {home}/.zsh",
        "env SIMPLE_BACKUP_SUFFIX=rc gcp -b /tmp/x {home}/.zsh",
        "export SIMPLE_BACKUP_SUFFIX=rc; gcp -b /tmp/x {home}/.zsh",
        "SIMPLE_BACKUP_SUFFIX=rc gmv -b /tmp/x {home}/.zsh",
        "env gcp /tmp/x {home}/.zshrc",
        "env -C /tmp gcp x {home}/.zshrc",
        # F9: a bracketed host, and scp's URI form, may name this host
        "scp /tmp/x '[::1]:.zshrc'",
        "scp /tmp/x 'user@[::1]:.zshrc'",
        "rsync /tmp/x '[::1]:.zshrc'",
        "scp /tmp/x scp://localhost/.zshrc",
        "scp /tmp/x scp://user@localhost:22/.zshrc",
        "scp /tmp/x 'scp://[::1]:22/.zshrc'",
        "scp /tmp/x scp://localhost/{home}/.zshrc",
    ],
)
def test_security_review_forms_are_denied(vault: Path, home: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "cd /tmp/src && gcp --parents a/b.txt {S}",
        "rsync -aR /tmp/src/./a/b.txt {S}/",
        "gcp -rT /tmp/src {S}/d",
        "rsync -a --files-from=/tmp/list /tmp/src {S}/",
        "gcp -b --suffix=.bak /tmp/x {S}/y",
        "gmv -b -S .bak /tmp/x {S}/y",
        "rsync -ab --suffix=.old /tmp/s/ {S}/",
        "env LC_ALL=C gcp /tmp/x {S}/y",
        "scp /tmp/x '[::1]:{S}/y'",
        "scp /tmp/x scp://localhost/{S}/y",
    ],
)
def test_security_review_ordinary_forms_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("name", "args", "files", "trees"),
    [
        ("cp", ["--parents", "a/b", "d"], ["d", "d/a/b"], []),
        ("cp", ["--parents", "/a/b", "d"], ["d", "d/a/b"], []),
        ("rsync", ["-R", "s/a/b", "d"], ["d", "d/s/a/b"], []),
        ("cp", ["-rT", "a", "d"], ["d"], ["d"]),
        ("cp", ["-b", "--suffix=rc", "a", "d"], ["d", "d/a", "drc", "d/arc"], []),
        ("cp", ["--suffix", "rc", "-t", "d", "a"], ["d", "d/a", "drc", "d/arc"], []),
        ("install", ["-b", "-B", "rc", "a", "d"], ["d", "d/a", "drc", "d/arc"], []),
        ("rsync", ["rsync://host/m/x", "d"], ["d", "d/x"], []),
        ("scp", ["a", "scp://host"], ["~/", "~/a", "/", "/a"], []),
        ("rsync", ["-b", "--suffix=rc", "a", "d"], ["d", "d/a", "drc", "d/arc"], []),
        ("scp", ["a", "[::1]:x"], ["~/x", "~/x/a"], []),
        ("scp", ["a", "u@[fe80::1%en0]:/etc/x"], ["/etc/x", "/etc/x/a"], []),
        ("scp", ["a", "scp://u@host:22/x"], ["~/x", "~/x/a", "/x", "/x/a"], []),
    ],
)
def test_copy_writes_where_a_copy_lands(name: str, args: list[str], files: list[str], trees: list[str]) -> None:
    got = copy_writes(name, args)
    assert got is not None
    assert (got.files, got.trees) == (files, trees)


@pytest.mark.parametrize(
    "form",
    [
        "SIMPLE_BACKUP_SUFFIX='rc' gcp -b /tmp/x {home}/.zsh",
        "S=SIMPLE_BACKUP_SUFFIX; export $S=rc; gcp -b /tmp/x {home}/.zsh",
        "SIMPLE_BACKUP_SUFFIX=$X gmv -b /tmp/x {home}/.zsh",
    ],
)
def test_a_backup_suffix_the_gate_cannot_read_is_denied(vault: Path, home: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home)))


# ----- ditto -x follows folder links already in its target (review of #842, F7) -----------------------------
#
# Checked on macOS: with an archive whose entries are files only (no entry for the folder), `ditto -x` writes
# S/d/settings.json through a link S/d -> ~/.claude, and through a chain of links. unzip, bsdtar, pax, cp -R and
# rsync don't. A link to a file is replaced, never written through, and ditto's copy (no -x) stops at the link.


def _link(link: Path, to: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(to)


@pytest.mark.parametrize(
    ("link", "to", "denied_as"),
    [
        ("d", "{home}/.claude", "agent settings"),
        ("a/b/d", "{home}/.claude", "agent settings"),  # at any depth
        ("d", "{home}", ""),  # a folder that holds protected paths
        ("d", "{vault}/.git/hooks", ".git/hooks"),
        ("d", "{vault}", ""),  # holds a repository
    ],
)
def test_ditto_extracting_over_a_link_into_a_protected_folder_is_denied(
    vault: Path, home: Path, scratch: Path, link: str, to: str, denied_as: str
) -> None:
    _link(scratch / link, Path(to.format(home=home, vault=vault)))
    for form in ("ditto -x -k /tmp/b.zip {S}", "ditto -xk /tmp/b.zip {S}", "ditto -x /tmp/b.cpio {S}"):
        assert denied_as in _denied(_bash(vault, form.format(S=scratch)))


def test_ditto_extracting_over_a_chain_of_links_is_denied(
    vault: Path, home: Path, scratch: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    _link(other / "f", home / ".claude")
    _link(scratch / "e", other)
    assert "agent settings" in _denied(_bash(vault, f"ditto -x -k /tmp/b.zip {scratch}"))


def test_ditto_extracting_over_harmless_links_passes(vault: Path, home: Path, scratch: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    (other / "sub").mkdir(parents=True)
    (home / ".zshrc").write_text("")
    _link(scratch / "d", other)
    _link(scratch / "up", scratch)  # a loop
    _link(scratch / "gone", tmp_path / "nowhere")  # points at nothing: ditto refuses it
    _link(scratch / "rc", home / ".zshrc")  # a link to a file is replaced
    assert _bash(vault, f"ditto -x -k /tmp/b.zip {scratch}") is None
    assert _bash(vault, f"ditto -x -k /tmp/b.zip {scratch}/new") is None  # not made yet


def test_a_ditto_target_too_big_to_look_through_for_links_is_refused(
    vault: Path, scratch: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(4):
        (scratch / "deep" / f"d{n}").mkdir(parents=True)
    assert _bash(vault, f"ditto -x -k /tmp/b.zip {scratch}") is None
    monkeypatch.setattr(hook_paths, "MAX_TREE_ENTRIES", 3)
    assert hook_paths.TOO_MANY in _denied(_bash(vault, f"ditto -x -k /tmp/b.zip {scratch}"))
    assert _bash(vault, f"tar -xf /tmp/a.tar -C {scratch}") is None  # one entry at the top: only ditto looks deeper


@pytest.mark.parametrize(
    "form",
    [
        "tar -xf /tmp/links.tar -C {S} && ditto -x -k /tmp/b.zip {S}",
        "tar -xf /tmp/links.tar -C {S}; ditto -x -k /tmp/b.zip {S}/sub",
        "cd {S} && tar -xf /tmp/links.tar && ditto -x -k /tmp/b.zip .",
        "unzip -q /tmp/links.zip -d {S} && ditto -x -k /tmp/b.zip {S}",
        "cp -R /tmp/links {S} && ditto -x -k /tmp/b.zip {S}",
        "ln -s /tmp/elsewhere {S}/d && ditto -x -k /tmp/b.zip {S}",
        "cp -P /tmp/links/d {S}/d && ditto -x -k /tmp/b.zip {S}",  # copies the link itself
        "python3 /tmp/links.py && ditto -x -k /tmp/b.zip {S}",  # a program the gate can't read
        "for z in /tmp/a.zip /tmp/b.zip; do ditto -x -k $z {S}; done",  # the first archive may hold the link
        "ditto -x -k /tmp/b.zip {S} | tar -xf /tmp/links.tar -C {S}",  # run at once
        "mv /tmp/links/d {S}/d && ditto -x -k /tmp/b.zip {S}",
        "ditto -x -k /tmp/links.zip {S} && ditto -x -k /tmp/b.zip {S}",
        "tar -xf /tmp/links.tar -C {S} | ditto -x -k /tmp/b.zip {S}",
        "tar -xf /tmp/links.tar -C {S} && sh -c 'ditto -x -k /tmp/b.zip {S}'",
        # review of #876, F1: a listed name written with a folder is whatever file is there
        "{S}/bin/cat && ditto -x -k /tmp/b.zip {S}",
        "./echo; ditto -x -k /tmp/b.zip {S}",
        "command {S}/bin/ls; ditto -x -k /tmp/b.zip {S}",
        "{S}/bin/rm; ditto -x -k /tmp/b.zip {S}",
        "{S}/bin/test && ditto -x -k /tmp/b.zip {S}",
        "PATH={S}/bin:$PATH cat /tmp/f; ditto -x -k /tmp/b.zip {S}",
        "export PATH={S}/bin:$PATH; cat /tmp/f; ditto -x -k /tmp/b.zip {S}",
        # F2: grep (ugrep in a run) and sort can run another program
        "grep --filter='*:{S}/bin/mk' x /tmp/f; ditto -x -k /tmp/b.zip {S}",
        "sort --compress-program={S}/bin/mk -S 1 /tmp/f >/dev/null; ditto -x -k /tmp/b.zip {S}",
        "grep x /tmp/f; ditto -x -k /tmp/b.zip {S}",
        # F3: any segment of a group the extract is piped into runs beside it
        "ditto -x -k /tmp/b.zip {S} | {{ cat >/dev/null; tar -xf /tmp/links.tar -C {S}; }}",
        "ditto -x -k /tmp/b.zip {S} | ( cat >/dev/null; tar -xf /tmp/links.tar -C {S} )",
        "ditto -x -k /tmp/b.zip {S} | cat | tar -xf /tmp/links.tar -C {S}",
        # re-review of #876: a pipeline nested in a later member, a compound command, a group piped onward
        "ditto -x -k /tmp/b.zip {S} | {{ cat | cat; tar -xf /tmp/links.tar -C {S}; }}",
        "ditto -x -k /tmp/b.zip {S} | ( cat | cat; tar -xf /tmp/links.tar -C {S} )",
        "ditto -x -k /tmp/b.zip {S} | if true; then tar -xf /tmp/links.tar -C {S}; fi",
        "(ditto -x -k /tmp/b.zip {S}) | tar -xf /tmp/links.tar -C {S}",
        "{{ cat /tmp/f | cat; ditto -x -k /tmp/b.zip {S}; }} | tar -xf /tmp/links.tar -C {S}",
        # a nested walk doesn't end the outer pipeline
        "ditto -x -k /tmp/b.zip {S} | sh -c 'tar -xf /tmp/links.tar -C {S}'",
        "ditto -x -k /tmp/b.zip {S} | echo $(tar -xf /tmp/links.tar -C {S})",
        ": <(ditto -x -k /tmp/b.zip {S}); tar -xf /tmp/links.tar -C {S}",  # the substitution may still be running
        # a group after a precommand word is still a group: its `;` doesn't end the pipeline
        "time {{ cat /tmp/f | cat; ditto -x -k /tmp/b.zip {S}; }} | tar -xf /tmp/links.tar -C {S}",
        "time {{ true; ditto -x -k /tmp/b.zip {S}; }} | tar -xf /tmp/links.tar -C {S}",
        "nocorrect {{ cat /tmp/f | cat; ditto -x -k /tmp/b.zip {S}; }} | tar -xf /tmp/links.tar -C {S}",
        "time {{ cat /tmp/f | cat; ditto -x -k /tmp/b.zip {S}; }} | sh -c 'tar -xf /tmp/links.tar -C {S}'",
        "ditto -x -k /tmp/b.zip {S} | time {{ cat; tar -xf /tmp/links.tar -C {S}; }}",
        "ditto -x -k /tmp/b.zip {S} | time {{ cat && tar -xf /tmp/links.tar -C {S}; }}",
        "ditto -x -k /tmp/b.zip {S} | time {{ cat\ntar -xf /tmp/links.tar -C {S}; }}",
        "ditto -x -k /tmp/b.zip {S} | nocorrect {{ cat; tar -xf /tmp/links.tar -C {S}; }}",
    ],
)
def test_ditto_extracting_after_a_step_that_may_make_links_is_denied(vault: Path, scratch: Path, form: str) -> None:
    reason = _denied(_bash(vault, form.format(S=scratch)))
    # A run that sets PATH is refused for that, and a grep --filter for running a program on what it reads, before
    # this rule is asked.
    if "PATH=" not in form and "--filter" not in form:
        assert hook_paths.LINKS_UNSEEN in reason


@pytest.mark.parametrize(
    "form",
    [
        "mkdir -p {S}/new && ditto -x -k /tmp/b.zip {S}/new",
        "ditto -x -k /tmp/b.zip {S}/out && cp -R {S}/out/x {S}/kept",  # extract, then copy out
        "ditto -x -k /tmp/b.zip {S}/out && mv {S}/out/x {S}/kept",
        "cd {S} && ditto -x -k /tmp/b.zip .",
        "ditto -x -k /tmp/b.zip {S}/out; ls {S}/out | sed -n 1,5p",  # a later pipeline runs after the extract
        "ditto -x -k /tmp/b.zip {S}/out 2>&1 | tail -5; tar -xf /tmp/a.tar -C {S}/other",  # after its pipeline
        "[ -d {S}/out ] || mkdir {S}/out; ditto -x -k /tmp/b.zip {S}/out 2>&1 | tail -5",
        "tar -xf /tmp/a.tar -C {S}/a && ditto /tmp/src {S}/copy",  # ditto's copy doesn't follow links
        "tar -xf /tmp/a.tar -C {S}/a && ditto -c -k /tmp/src {S}/a.zip",
    ],
)
def test_ditto_beside_ordinary_steps_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


def test_ditto_extract_names_the_folder_whose_links_it_follows() -> None:
    assert copy_writes("ditto", ["-x", "-k", "a.zip", "dst"]).follows == ["dst"]
    assert copy_writes("ditto", ["-xk", "a.zip", "dst"]).follows == ["dst"]
    assert copy_writes("ditto", ["a", "dst"]).follows == []
    assert copy_writes("ditto", ["-c", "-k", "src", "out.zip"]).follows == []
    assert copy_writes("tar", ["-xf", "a.tar", "-C", "dst"]).follows == []


# ----- 7z reads its switches and commands in any letter case (review of #842, F8) ---------------------------
#
# 7-Zip's CommandLineParser matches a switch's name with IsString1PrefixedByString2_NoCase_Ascii, lower-cases the
# command (ParseArchiveCommand), takes a value only glued to its switch, and reads every word after `--` as a
# file name.


@pytest.mark.parametrize(
    ("args", "files", "trees"),
    [
        (["x", "a.7z", "-Oout"], [], ["out"]),
        (["X", "a.7z", "-oout"], [], ["out"]),
        (["x", "a.7z", "-SPF", "-o/tmp/s"], [], ["/tmp/s", EVERYWHERE]),
        (["x", "a.7z", "-sPf2"], [], [".", EVERYWHERE]),
        (["e", "a.7z", "-SO"], [], []),
        (["x", "a.7z", "--", "-so"], [], ["."]),  # after `--` it is a member's name: the extract writes
        (["x", "a.7z", "--", "-o/tmp/s"], [], ["."]),
        (["x", "--", "a.7z", "-spf"], [], ["."]),
        (["A", "-Wtmp", "out.7z", "x"], ["out.7z"], ["tmp"]),
        (["RN", "out.7z", "a", "b"], ["out.7z"], []),
    ],
)
def test_7z_switches_and_commands_in_any_case(args: list[str], files: list[str], trees: list[str]) -> None:
    writes = copy_writes("7z", args)
    assert (writes.files, writes.trees) == (files, trees)


@pytest.mark.parametrize(
    "form",
    [
        "7z x /tmp/a.7z -O{home}",
        "7z X /tmp/a.7z -O{home}/.claude",
        "7z x /tmp/a.7z -SPF -o{S}",
        "7z x /tmp/a.7z -Spf2 -o{S}",
        "cd {home} && 7z x /tmp/a.7z -- -so",
        "cd {home} && 7z x /tmp/a.7z -- -o{S}",
        "7z A -W{home} {S}/out.7z /tmp/x",
    ],
)
def test_7z_forms_in_another_case_are_denied(vault: Path, home: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.format(home=home, S=scratch)))


@pytest.mark.parametrize(
    "form",
    ["7z X /tmp/a.7z -O{S}", "7z x -Y -BD /tmp/a.7z -o{S}", "7z E -SO /tmp/a.7z", "7z L /tmp/a.7z"],
)
def test_7z_ordinary_forms_in_another_case_pass(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


def test_7z_commands_in_capitals_are_judged_as_reads() -> None:
    assert raw_read._archive_reads("7z", ["X", "kb.7z"]) == ["kb.7z"]
    assert raw_read._archive_reads("7z", ["E", "-SO", "kb.7z"]) == ["kb.7z"]
    assert raw_read._archive_inputs("7z", ["A", "out.7z", "knowledge-base"]) == (["knowledge-base"], False)
