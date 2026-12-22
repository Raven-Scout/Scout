"""kb-read-gate: a write through a link the same command made is judged where the link points.

The write judge read each path as spelled, and resolved only links already on disk, so a command that first made a
link and then copied or extracted through it wrote wherever the link pointed unjudged: ``ln -s ~/code/repo /tmp/s
&& tar -xf a.tar -C /tmp/s`` into a repository's root, ``ln -s repo/.git/hooks h && cp x h/pre-commit`` into its
hooks (round-2 security review of #842). The links a command makes (``ln``, ``gln``, ``link``, ``cp -s``) are now
kept, and a later write, copy, extract or removal that crosses one is judged at the link's target as well.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths
from scout.kb.live_run import run_escape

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
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    prefix = tmp_path / "brew"
    (prefix / "bin").mkdir(parents=True)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", (str(prefix),))
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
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
def code(tmp_path: Path) -> Path:
    """A folder of checkouts outside the vault: ``code/repo`` is a repository, ``code/plain`` a plain folder."""
    root = tmp_path / "code"
    (root / "repo" / ".git" / "hooks").mkdir(parents=True)
    (root / "repo" / ".git" / "config").write_text("[core]\n")
    (root / "plain").mkdir()
    return root.resolve()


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


@pytest.mark.parametrize(
    "form",
    [
        # The review's two shapes.
        "ln -s {C}/repo {S}/s && tar -xf /tmp/a.tar -C {S}/s",
        "ln -s {C}/repo/.git/hooks {S}/h && cp /tmp/x {S}/h/pre-commit",
        # The same through the other copy and extract programs.
        "ln -s {C}/repo {S}/s && unzip -o /tmp/a.zip -d {S}/s",
        "ln -s {C}/repo {S}/s && ditto /tmp/src {S}/s",
        "ln -s {C}/repo {S}/s && rsync -a /tmp/src/ {S}/s",
        "ln -s {C}/repo {S}/s && rsync -a /tmp/src/ {S}/s/",
        "ln -s {C}/repo {S}/s && 7z x /tmp/a.7z -o{S}/s",
        "ln -s {C}/repo {S}/s && cp -R /tmp/src/ {S}/s",
        "ln -s {C}/repo {S}/s && cd {S}/s && tar -xf /tmp/a.tar",
        "ln -s {C}/repo/.git {S}/g && tar -xf /tmp/a.tar -C {S}/g/hooks",
        "ln -s {C}/repo/.git/hooks {S}/h && unzip /tmp/a.zip -d {S}/h",
        "ln -s {C}/repo/.git {S}/g && cp /tmp/x {S}/g/config",
        "ln -s {C}/repo/.git {S}/g && echo x > {S}/g/hooks/pre-commit",
        "ln -s {C}/repo/.git/hooks {S}/h && split -a1 -l1 /tmp/x {S}/h/pre-commi",
        # Spellings of ln: forced, no-dereference, GNU's name, -t, a folder the link lands in, `;` and `||`.
        "ln -sf {C}/repo {S}/s && tar -xf /tmp/a.tar -C {S}/s",
        "ln -sfn {C}/repo {S}/s; tar -xf /tmp/a.tar -C {S}/s",
        "gln -s {C}/repo {S}/s || tar -xf /tmp/a.tar -C {S}/s",
        "ln --symbolic {C}/repo {S}/s && tar -xf /tmp/a.tar -C {S}/s",
        "ln -s -t {S} {C}/repo && tar -xf /tmp/a.tar -C {S}/repo",
        "ln -s --target-directory={S} {C}/repo && tar -xf /tmp/a.tar -C {S}/repo",
        "ln -s {C}/repo {S}/ && tar -xf /tmp/a.tar -C {S}/repo",
        "ln -s {C}/repo/.git/hooks {S}/x && cp /tmp/x {S}/x/hooks/pre-commit",  # {S}/x a folder: {S}/x/hooks
        # Relative targets: a symlink's is read from its own folder, -r's and a hard link's from the shell's.
        "cd {S} && ln -s ../code/repo s && tar -xf /tmp/a.tar -C s",
        "cd {S} && ln -s ../code/repo/.git/hooks h && cp /tmp/x h/pre-commit",
        "cd {C} && ln -sr repo {S}/s && tar -xf /tmp/a.tar -C {S}/s",
        # A link's spelling, put in from a variable or the home.
        "d={S}/s; ln -s {C}/repo $d && tar -xf /tmp/a.tar -C $d",
        "ln -s {C}/repo ~/s && tar -xf /tmp/a.tar -C $HOME/s",
        # A chain of links, and `..` through a link (where the kernel lands, not the spelling's parent).
        "ln -s {C}/repo {S}/a && ln -s {S}/a/.git {S}/b && cp /tmp/x {S}/b/hooks/pre-commit",
        "ln -s {C}/repo/.git {S}/g && tar -xf /tmp/a.tar -C {S}/g/..",
        # A link made after the write, in a loop: the next pass writes through it.
        "for i in 1 2; do tar -xf /tmp/a.tar -C {S}/s; ln -sfn {C}/repo {S}/s; done",
        # Hard links and cp's symlinks.
        "link {C}/repo/.git/config {S}/c && cp /tmp/x {S}/c",
        "ln {C}/repo/.git/config {S}/c && cp /tmp/x {S}/c",
        "gcp -s {C}/repo/.git/config {S}/c && cp /tmp/x {S}/c",
        "gcp -rs {C}/repo/.git/hooks {S}/h && cp /tmp/x {S}/h/pre-commit",
        "gcp --symbolic-link {C}/repo/.git/config {S}/c && cp /tmp/x {S}/c",
    ],
)
def test_a_write_through_a_link_the_command_made_is_judged_where_it_points(
    vault: Path, code: Path, scratch: Path, form: str
) -> None:
    command = form.format(C=code, S=scratch)
    assert ".git" in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    ("form", "denied_as"),
    [
        ("ln -s {V}/.git {S}/g && tar -xf /tmp/a.tar -C {S}/g/hooks", ".git"),
        ("ln -s {V}/.git {S}/g && rm -rf {S}/g/hooks", ".git"),
        ("ln -s {V} {S}/v && unzip /tmp/a.zip -d {S}/v", ""),  # the vault's root holds .git: any form
        ("ln -s {V}/scripts {S}/r && cp /tmp/x {S}/r/scoutctl", "runner scripts"),
        ("ln -s {H} {S}/h && cp /tmp/x {S}/h/.zshrc", "startup files"),
        ("ln -s {H}/.claude {S}/c && cp /tmp/x {S}/c/settings.json", "agent settings"),
    ],
)
def test_a_link_to_a_protected_root_is_judged_as_that_root(
    vault: Path, home: Path, scratch: Path, form: str, denied_as: str
) -> None:
    command = form.format(V=vault, H=home, S=scratch)
    assert denied_as in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    "form",
    [
        'ln -s "$(pwd)" {S}/s && tar -xf /tmp/a.tar -C {S}/s',
        'ln -s "$UNSET_BY_ANYONE" {S}/s && cp /tmp/x {S}/s/y',
        "ln -s `pwd` {S}/s && unzip /tmp/a.zip -d {S}/s",
    ],
)
def test_a_write_through_a_link_to_a_place_the_gate_cant_work_out_is_refused(
    vault: Path, scratch: Path, form: str
) -> None:
    """ln's own operand already refuses these; a write through the link would be refused as unresolved too."""
    _denied(_bash(vault, form.format(S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "ln -s {C}/plain {S}/s && tar -xf /tmp/a.tar -C {S}/s",
        "ln -s {S}/data {S}/cur && cp /tmp/x {S}/cur/file",
        "mkdir {S}/v1 && ln -sfn {S}/v1 {S}/current && unzip -o /tmp/a.zip -d {S}/current",
        "ln -s {C}/repo {S}/s && ls {S}/s",  # no write
        "ln -s {C}/repo {S}/s && cp /tmp/x {S}/other",  # a write not through the link
        "ln -s {C}/repo {S}/s && cp /tmp/x {S}/s2/x",  # s2 isn't s
        "ln -s {C}/repo {S}/s && tar -xf /tmp/a.tar -C {S}/s2",
        "cd {S} && ln -s ../code/plain p && tar -xf /tmp/a.tar -C p",
        "ln -s {C}/repo {S}/s && cp {S}/s/README /tmp/x",  # a read through the link
        "tar -xf /tmp/a.tar -C {S}/s && ln -s {S}/s {S}/latest",  # the write is into the link's target
    ],
)
def test_ordinary_links_pass(vault: Path, code: Path, scratch: Path, form: str) -> None:
    command = form.format(C=code, S=scratch)
    assert _bash(vault, command) is None, command


@pytest.fixture
def alias(tmp_path: Path, scratch: Path) -> Path:
    """Another spelling of the scratch folder: a symlink to it, made before the command (as /tmp is /private/tmp)."""
    a = tmp_path / "alias"
    a.symlink_to(scratch)
    return a


@pytest.mark.parametrize(
    "form",
    [
        # The link spelled from the session's folder, the write spelled absolute, and the other way round.
        "ln -s {C}/repo notes/s && tar -xf /tmp/a.tar -C {V}/notes/s",
        "ln -s {C}/repo {V}/notes/s && tar -xf /tmp/a.tar -C notes/s",
        "ln -s {C}/repo/.git/hooks notes/h && cp /tmp/x {V}/notes/h/pre-commit",
        "cd notes && ln -s {C}/repo s && unzip /tmp/a.zip -d {V}/notes/s",
        "ln -s {C}/repo {V}/notes/s && cd notes && tar -xf /tmp/a.tar -C ./s",
        # A folder already on disk under another spelling (a symlink to it) is the same folder.
        "ln -s {C}/repo {A}/s && tar -xf /tmp/a.tar -C {S}/s",
        "ln -s {C}/repo {S}/s && tar -xf /tmp/a.tar -C {A}/s",
        "ln -s {C}/repo/.git {A}/g && cp /tmp/x {S}/g/hooks/pre-commit",
    ],
)
def test_a_link_is_matched_however_its_folder_is_spelled(
    vault: Path, code: Path, scratch: Path, alias: Path, form: str
) -> None:
    command = form.format(V=vault, C=code, S=scratch, A=alias)
    assert ".git" in _denied(_bash(vault, command)), command


@pytest.mark.parametrize(
    "form",
    [
        "ln -s {C}/plain notes/p && tar -xf /tmp/a.tar -C {V}/notes/p",
        "ln -s {C}/repo {A}/s && tar -xf /tmp/a.tar -C {S}/t",
    ],
)
def test_an_ordinary_link_spelled_two_ways_passes(
    vault: Path, code: Path, scratch: Path, alias: Path, form: str
) -> None:
    command = form.format(V=vault, C=code, S=scratch, A=alias)
    assert _bash(vault, command) is None, command


def test_without_a_gate_a_write_through_a_link_into_a_git_folder_is_still_named() -> None:
    assert run_escape("ln -s r/.git/hooks h && cp /tmp/x h/pre-commit") == ".git/hooks"
    assert run_escape("ln -s r/.git g && tar -xf /tmp/a.tar -C g/hooks") == ".git/hooks"
    assert run_escape("ln -s r/.git g && echo x > g/config") == ".git/config"
    assert run_escape("ln -s r/plain p && cp /tmp/x p/y") is None


# Security review of #856 (B1–B6) and its false denies.


@pytest.fixture
def links(tmp_path: Path, home: Path) -> Path:
    """A folder already on disk holding a link to the agent settings folder."""
    root = tmp_path / "links"
    root.mkdir()
    (root / "d").symlink_to(home / ".claude")
    return root.resolve()


@pytest.fixture
def clean(tmp_path: Path) -> Path:
    root = tmp_path / "clean"
    (root / "a").mkdir(parents=True)
    return root.resolve()


def _fill(form: str, **paths: Path) -> str:
    return form.format(**{k: str(v) for k, v in paths.items()})


def test_links_that_point_inside_themselves_are_refused_at_once(
    vault: Path, home: Path, scratch: Path, judge: _Judge
) -> None:
    """B1: each re-point of a link into itself multiplied the places a write was followed to, so eight of them held
    the hook past its 15 s timeout, which allows the call. The places one path is followed to are capped: the
    command costs ~4,300 link steps, where the multiplied places ran to the budget's cap."""
    repoints = "; ".join(f"ln -sfn {scratch}/l/a{i} {scratch}/l" for i in range(8))
    for tail in (f"cp /tmp/x {scratch}/l/y; cp /tmp/x {home}/.zshrc", f"cp /tmp/x {scratch}/l/y"):
        out, work = judge(f"{repoints}; {tail}")
        _denied(out)
        assert work.steps < 15_000


_CHAIN = "; ".join(["ln -s {H} {S}/l0", *(f"ln -s l{i} {{S}}/l{i + 1}" for i in range(10)), "cp /tmp/x {S}/l10/.zshrc"])


@pytest.mark.parametrize(
    "form",
    [
        # B2: a case-insensitive disk takes LINK for link.
        "ln -s {H} {S}/link; cp /tmp/x {S}/LINK/.zshrc",
        "ln -s {H} {S}/Link; cp /tmp/x {S}/link/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/H/.ZSHRC",
        "ln -s {C}/repo {S}/s && tar -xf /tmp/a.tar -C {S}/S",
        # B3: a chain longer than eight links.
        _CHAIN,
        # B4: a link made through, or inside, an earlier link lands where that one points.
        "ln -s {T}/a {S}/l; ln -s {H} {S}/l/k; cp /tmp/b {T}/a/k/.zshrc",
        "ln -s {T}/a {S}/l; ln -s {H} {S}/l; cp /tmp/b {T}/a/home/.zshrc",
        "ln -s {T}/a {S}/l; cd {S}/l; ln -s {H} k; cp /tmp/b {T}/a/k/.zshrc",
        "ln -s {T} {S}/l; ln -s ../home {S}/l/k; cp /tmp/b {T}/k/.zshrc",
        "ln -s {H} {S}/h; ln -sf /tmp/.zshrc {S}/h",
        # B5: a copy or move of a made link, or of one already on disk, is a link too.
        "ln -s {H} {S}/h; cp -a {S}/h {S}/h2; cp /tmp/x {S}/h2/.zshrc",
        "ln -s {H} {S}/h; cp -R {S}/h {S}/h2; cp /tmp/x {S}/h2/.zshrc",
        "ln -s {H} {S}/h; cp -P {S}/h {S}/h2; cp /tmp/x {S}/h2/.zshrc",
        "mkdir {S}/m; ln -s {H} {S}/m/h; mv {S}/m {S}/m2; cp /tmp/x {S}/m2/h/.zshrc",
        "mkdir {S}/m; ln -s {H} {S}/m/h; cp -R {S}/m {S}/m2; cp /tmp/x {S}/m2/h/.zshrc",
        "ln -s {H} {S}/h; mkdir {S}/k; rsync -a {S}/h {S}/k/; cp /tmp/x {S}/k/h/.zshrc",
        "mkdir {S}/m; ln -s {H} {S}/m/h; ditto {S}/m {T}/k; cp /tmp/x {T}/k/h/.zshrc",
        "cp -a {L}/d {S}/d2; cp /tmp/x {S}/d2/settings.json",
        "mv {L} {S}/k; cp /tmp/x {S}/k/d/settings.json",
        "rsync -a {L}/ {S}/k/; cp /tmp/x {S}/k/d/settings.json",
        "cp -a {L}/. {S}/k/; cp /tmp/x {S}/k/d/settings.json",
        # B5: what an extract writes can't be known, links included: a later write below it is refused.
        "ln -s {H} {S}/h; tar -cf {S}/a.tar -C {S} h; mkdir {S}/q; tar -xf {S}/a.tar -C {S}/q; cp /tmp/x {S}/q/h/y",
        "unzip -q /tmp/a.zip -d {S}/u; cp /tmp/x {S}/u/l/settings.json",
        # B6: the forms the gate's own judge fills in, and globs and braces that may name the link.
        "ln -s {H} {S}/h; cp /tmp/x {S}/${{x:-h}}/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/${{x-h}}/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/${{x:=h}}/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/h${{x:+z}}/.zshrc",
        "ln -s {H} {S}/${{x:-h}}; cp /tmp/x {S}/h/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/h*/.zshrc",
        "ln -s {H} {S}/h; cp /tmp/x {S}/?/.zshrc",
        "ln -s {H} {S}/h; tee {S}/{{h,i}}/.zshrc < /tmp/x",
        # A removal through the link (its trailing slash) is still judged at the target.
        "ln -s {H}/.claude {S}/c; rm -rf {S}/c/",
    ],
)
def test_the_reviews_shapes_are_refused(
    vault: Path, home: Path, code: Path, scratch: Path, links: Path, clean: Path, form: str
) -> None:
    command = _fill(form, H=home, C=code, S=scratch, L=links, T=clean)
    _denied(_bash(vault, command))


@pytest.mark.parametrize(
    "form",
    [
        # Removing or renaming the link itself takes nothing from where it points.
        "ln -s {H} {S}/h; rm {S}/h",
        "ln -s {H} {S}/h; unlink {S}/h",
        "ln -s {H} {S}/h; rm -f {S}/h",
        "ln -s {H} {S}/h; mv {S}/h {S}/h2",
        "ln -s {H}/.claude {S}/c; rm {S}/c",
        # A link to the vault or above it is the KB read gate's to deny (test_a_link_to_the_vault_is_denied).
        "ln -s {S}/other {S}/v && ls {S}/v/notes && rm {S}/v",
        # A link alone writes nothing through itself, though `g` may be a folder (second walk).
        "ln -s {C}/repo/.git/hooks {S}/hk",
        "ln -s {C}/repo/.git {S}/g",
        # Ordinary copies, extracts and links next to each other.
        "tar -xf /tmp/a.tar -C {S}/s && ln -s {S}/s {S}/latest",
        "cp -R {C}/plain {S}/p && echo x > {S}/p/y",
        "mv {C}/plain {S}/p && echo x > {S}/p/y",
        "tar -xf /tmp/a.tar -C {S}/out && rm -rf {S}/out",
        "ln -sfn {S}/releases/v1 {S}/current; ln -sfn {S}/releases/v2 {S}/current; cp /tmp/x {S}/current/y",
    ],
)
def test_the_reviews_false_denies_pass(vault: Path, home: Path, code: Path, scratch: Path, form: str) -> None:
    command = _fill(form, H=home, V=vault, C=code, S=scratch)
    assert _bash(vault, command) is None, command


def test_a_link_to_the_vault_is_denied(vault: Path, scratch: Path) -> None:
    """A link to the vault plants one above the KB, where a later read through it can't be seen (the KB read gate)."""
    _denied(_bash(vault, f"ln -s {vault} {scratch}/v && ls {scratch}/v/notes && rm {scratch}/v"))


@pytest.fixture
def nested(tmp_path: Path, home: Path) -> Iterator[Path]:
    """A folder on disk whose ``sub/r`` is a relative link to ``t``, itself a link to the agent settings folder, with
    an unreadable folder beside them."""
    root = tmp_path / "nested"
    (root / "sub").mkdir(parents=True)
    (root / "t").symlink_to(home / ".claude")
    (root / "sub" / "r").symlink_to("../t")
    (root / "shut").mkdir()
    (root / "shut").chmod(0)
    yield root.resolve()
    (root / "shut").chmod(0o755)


@pytest.fixture(scope="module")
def big(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with more entries than one command may read looking for links."""
    from scout.kb import live_run

    root = tmp_path_factory.mktemp("big")
    for i in range(live_run.MAX_SCANNED_ENTRIES + 1):
        (root / f"f{i}").touch()
    return root.resolve()


@pytest.fixture(scope="module")
def b96(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder of 4,096 empty folders, as wide as a node_modules: exactly what one command may read."""
    root = tmp_path_factory.mktemp("wide") / "b96"
    root.mkdir()
    for i in range(4096):
        (root / f"f{i}").mkdir()
    return root.resolve()


@pytest.mark.parametrize(
    "form",
    [
        "cp -R {N} {S}/k; cp /tmp/x {S}/k/sub/r/settings.json",  # a relative link, read from its copy's folder
        "ln -s {H} {S}/h; mkdir {S}/k; cp -R -t {S}/k {S}/h; cp /tmp/x {S}/k/h/.zshrc",
        "cp -R {B} {S}/k; cp /tmp/x {S}/k/l/settings.json",  # too big to look through: what's below is unknown
        'ln -s {H} {S}/h; cp -R "$(pwd)"/a {S}/k; cp /tmp/x {S}/k/y',  # a copy that may carry the link anywhere
        'ln -s {H} {S}/h; cp /tmp/x "$(pwd)"/y',
    ],
)
def test_copies_the_gate_cant_follow_are_refused(
    vault: Path, home: Path, scratch: Path, nested: Path, big: Path, form: str
) -> None:
    _denied(_bash(vault, _fill(form, H=home, S=scratch, N=nested, B=big)))


def test_a_glob_that_cant_name_a_made_link_is_judged_as_before(vault: Path, home: Path, code: Path) -> None:
    command = _fill("ln -s {H} {C}/plain/h; cp /tmp/x {C}/repo/src*/y", H=home, C=code)
    assert _bash(vault, command) is None


def test_a_link_to_a_place_the_gate_cant_read_refuses_a_write_through_it() -> None:
    """A target the gate's own reading can't fill in refuses a write that crosses the link, even when the link itself
    passed (here a protect that passes everything, and a reading that can't fill in ``$UNSEEN``)."""
    command = 'ln -sT "$UNSEEN" /tmp/s && cp /tmp/x /tmp/s/y'
    found = run_escape(command, protect=lambda _p, _k: None, place=lambda p: None if "$UNSEEN" in p else p)
    assert found == hook_paths.UNRESOLVED
    assert run_escape("ln -s /tmp/t /tmp/s && cp /tmp/x /tmp/s/y", protect=lambda _p, _k: None) is None


def test_without_a_gate_a_link_is_placed_from_the_home_and_the_session_folder() -> None:
    home, here = "/nonexistent-scout-home", "/nonexistent-scout-session"
    assert run_escape("ln -s ~/r/.git g && echo x > g/config", home=home) == ".git/config"
    assert run_escape("ln -s /r/.git/hooks && cp /tmp/x hooks/pre-commit", session_cwd=here) == ".git/hooks"


# Security review of #856, round 2.


# A command's cost is asserted as the work the shell check does, not as seconds: these tests run beside the rest of the
# suite, and on a loaded CI runner a command that takes 0.4 s here took 5.8 s. Each regression they guard against was
# a blow-up of work (a folder listed once a copy, values crossed with each other), so it shows in the counts on any
# machine. The wall-clock ceiling stays only as a backstop for a hang the counts can't see.
GROSS_SLOWDOWN_S = 60.0


@dataclass
class _Work:
    """What the shell check spent judging one command: :data:`live_run.MAX_LINK_STEPS` steps (a value of a path a
    write follows through links, a record re-followed, a copy's source and destination pair), and the entries the
    link scan read off disk, with how often it listed each folder. The scan is counted from ``os.scandir`` itself, not
    from the gate's own budget."""

    seconds: float = 0.0
    steps: int = 0
    entries: int = 0
    listings: Counter[tuple[int, int]] = field(default_factory=Counter)

    def listed(self, folder: Path) -> int:
        info = folder.stat()
        return self.listings[(info.st_dev, info.st_ino)]


_Judge = Callable[[str], tuple[Any, _Work]]


class _CountedListing:
    """An ``os.scandir`` iterator that counts the entries it yields."""

    def __init__(self, entries: Any, work: _Work) -> None:
        self._entries, self._work = entries, work

    def __enter__(self) -> _CountedListing:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._entries.close()

    def __iter__(self) -> _CountedListing:
        return self

    def __next__(self) -> os.DirEntry[str]:
        entry = next(self._entries)
        self._work.entries += 1
        return entry

    def close(self) -> None:
        self._entries.close()


@pytest.fixture
def judge(vault: Path, monkeypatch: pytest.MonkeyPatch) -> _Judge:
    """``judge(command)``: the gate's answer for a run's Bash ``command``, and the :class:`_Work` it took."""
    from scout.kb import live_run

    current: list[_Work] = []
    scanning = [0]
    real_scandir, real_disk_scan, real_run_escape = os.scandir, live_run._disk_scan, live_run.run_escape

    def counting_scandir(path: Any = ".") -> Any:
        entries = real_scandir(path)
        if not (scanning[0] and current):
            return entries
        info = os.stat(path)
        current[-1].listings[(info.st_dev, info.st_ino)] += 1
        return _CountedListing(entries, current[-1])

    def counting_disk_scan(source: str) -> Any:
        scanning[0] += 1
        try:
            return real_disk_scan(source)
        finally:
            scanning[0] -= 1

    def counting_run_escape(*args: Any, **kwargs: Any) -> Any:
        try:
            return real_run_escape(*args, **kwargs)
        finally:
            if current:
                current[-1].steps += live_run.MAX_LINK_STEPS - live_run._STATE["link_steps"]

    monkeypatch.setattr(os, "scandir", counting_scandir)
    monkeypatch.setattr(live_run, "_disk_scan", counting_disk_scan)
    monkeypatch.setattr(live_run, "run_escape", counting_run_escape)

    def run(command: str) -> tuple[Any, _Work]:
        work = _Work()
        current.append(work)
        start = time.monotonic()
        try:
            out = _bash(vault, command)
        finally:
            current.pop()
        work.seconds = time.monotonic() - start
        print(f"\n{work.seconds:.2f}s, {work.steps} link steps, {work.entries} entries scanned: {command[:80]}")
        assert work.seconds < GROSS_SLOWDOWN_S, command[:120]
        return out, work

    return run


def test_a_loop_that_makes_many_links_is_judged_at_once(vault: Path, home: Path, judge: _Judge) -> None:
    """N1: a loop variable in both of ln's operands was crossed with itself, and every record re-followed every
    other, so 80 values took 468 s. Values go in step, the count is checked first, and past 64 links the command is
    refused at once; up to 64 pass. Each command costs at most ~16,000 link steps; crossed values ran 80 x 80
    records, each re-following the others."""
    values = " ".join(f"a{i}" for i in range(80))
    forty = " ".join(f"a{i}" for i in range(40))
    sources = " ".join(f"/tmp/src/a{i}" for i in range(40))
    plain = "; ".join(f"ln -s /tmp/t{i} /tmp/l{i}" for i in range(31))
    for command, refused in (
        (f"for f in {values}; do ln -sf /tmp/src/$f /tmp/dst/$f; done; cp /tmp/x {home}/.zshrc", True),
        (f"for f in {values}; do ln -sf /tmp/src/$f /tmp/dst/$f; done; echo x > /tmp/ok", True),
        (f"for f in {forty}; do ln -sf /tmp/src/$f /tmp/dst/$f; done; echo x > /tmp/ok", False),
        (f"cd /tmp/dst && ln -s {sources} . && echo x > /tmp/ok", False),
        (f"{plain}; echo x > /tmp/ok", False),
    ):
        out, work = judge(command)
        if refused:
            _denied(out)
        else:
            assert out is None, command
        assert work.steps < 50_000, command[:120]


def test_copies_of_wide_folders_share_one_scan(
    vault: Path, home: Path, scratch: Path, b96: Path, judge: _Judge
) -> None:
    """N2: each copy's source was looked through on its own, so 64 copies of a node_modules-wide folder took 29 s.
    One budget covers the command; a source is looked through once: the scan lists the folder once and reads at
    most :data:`live_run.MAX_SCANNED_ENTRIES` entries in all, where it read 64 x 4,096."""
    from scout.kb import live_run

    names = " ".join(["b96"] * 64)
    tail = f"cp /tmp/x {home}/.zshrc"
    outs = " ".join(f"/tmp/o{i}" for i in range(16))
    sixteen = " ".join(["b96"] * 16)
    nested = f"for s in {sixteen}; do for d in {outs}; do cp -R $s $d; done; done"
    for command in (
        f"cd {b96.parent}; for s in {names}; do cp -R $s /tmp/o; done; {tail}",
        f"cd {b96.parent}; cp -R {names} /tmp/o; {tail}",
        f"cd {b96.parent}; {nested}; {tail}",
    ):
        out, work = judge(command)
        _denied(out)
        assert work.listed(b96) == 1, command[:120]
        assert work.entries <= live_run.MAX_SCANNED_ENTRIES, command[:120]
    # One such folder is read whole: a write inside its copy is judged as usual.
    out, work = judge(f"cp -R {b96} {scratch}/b2; cp /tmp/x {scratch}/b2/f1/y")
    assert out is None
    assert work.listed(b96) == 1 and work.entries == live_run.MAX_SCANNED_ENTRIES


@pytest.mark.parametrize(
    "form",
    [
        # G-a: `..` through a folder the command made: the link is where the shell puts it.
        "mkdir {S}/p; ln -s {H} {S}/p/../h; cp /tmp/x {S}/h/.zshrc",
        "mkdir {S}/p; cd {S}/p; ln -s {H} ../h; cp /tmp/x {S}/h/.zshrc",
        "mkdir -p {S}/p/q; ln -s {H} {S}/p/q/h; cd {S}/p; mv q ../q2; cp /tmp/x {S}/q2/h/.zshrc",
        "mkdir -p {S}/p/q; ln -s {H} {S}/p/q/h; mv {S}/p/q {S}/p/../q2; cp /tmp/x {S}/q2/h/.zshrc",
        "mkdir {S}/p; tar -xf /tmp/a.tar -C {S}/p/..; cp /tmp/x {S}/l/settings.json",
        # G-b: a glob in the leading folder, matched against the link as the command spelled it.
        "ln -s {H} /tmp/{U}; cp /tmp/x2 /t?p/{U}/.zshrc",
        "ln -s {H} /tmp/{U}; cp /tmp/x2 /tm[p]/{U}/.zshrc",
        # G-c: an extract run again in a loop or a trap comes before the write on its next pass.
        "for i in 1 2; do cp /tmp/x {S}/q/l/settings.json; tar -xf /tmp/a.tar -C {S}/q; done",
        "trap 'cp /tmp/x {S}/q/l/settings.json' EXIT; tar -xf /tmp/a.tar -C {S}/q",
        # An unknown folder stays unknown where a copy or move takes it, and a mounted image is one too.
        "tar -xzf /tmp/a.tgz -C {S}/out && mv {S}/out {S}/out2 && cp /tmp/x {S}/out2/l/y",
        "tar -xzf /tmp/a.tgz -C {S}/out && cp -R {S}/out/sub {S}/k && cp /tmp/x {S}/k/l/y",
        "hdiutil attach /tmp/a.dmg -mountpoint {S}/q; cp /tmp/x {S}/q/l/settings.json",
        # A removal through a subfolder of an extract still goes through what the archive put there.
        "tar -xzf /tmp/a.tgz -C {S}/out && rm -rf {S}/out/sub/",
        "tar -xzf /tmp/a.tgz -C {S}/out && rm {S}/out/sub/x",
        # A quoted link name is literal, and a write through it is judged at its target.
        'ln -s {H} "{S}/b [1]"; cp /tmp/x "{S}/b [1]/.zshrc"',
        # ln -sf into a link to a repository's hooks writes a hook there.
        "ln -s {C}/repo/.git/hooks {S}/hk; ln -sf /tmp/pre-commit {S}/hk",
    ],
)
def test_the_second_reviews_shapes_are_refused(vault: Path, home: Path, code: Path, scratch: Path, form: str) -> None:
    unique = f"scout-856-{os.getpid()}"
    _denied(_bash(vault, _fill(form, H=home, C=code, S=scratch, U=Path(unique))))


def test_a_write_inside_an_unpacked_folder_says_so(vault: Path, scratch: Path) -> None:
    reason = _denied(_bash(vault, f"tar -xzf /tmp/a.tgz -C {scratch}/out && echo done > {scratch}/out/DONE"))
    assert "unpacked" in reason and f"{scratch}/out" in reason and "separate command" in reason


@pytest.mark.parametrize(
    "form",
    [
        # Removing or moving a file an extract left directly in its folder takes nothing anywhere else.
        "tar -xzf /tmp/a.tgz -C {S}/out && rm {S}/out/a.tgz",
        "tar -xzf /tmp/a.tgz -C {S}/out && rm -f {S}/out/a.tgz",
        "tar -xzf /tmp/a.tgz -C {S}/out && unlink {S}/out/a.tgz",
        "tar -xzf /tmp/a.tgz -C {S}/out && rm -rf {S}/out/sub",
        "cd {S} && tar -xzf a.tgz && rm a.tgz",
        "cd {S} && unzip -o a.zip && rm a.zip",
        "unzip -q /tmp/a.zip -d {S}/out && mv {S}/out/x.md {S}/x.md",
        "tar -xzf /tmp/a.tgz -C {S}/out && mv {S}/out {S}/out2",
        # Write first, extract after, in a command that doesn't repeat.
        "mkdir {S}/out && cp /tmp/a.tar {S}/out/ && tar -xf {S}/out/a.tar -C {S}/out",
        # Quoted names are literal.
        'ln -s /tmp/a "{S}/b (copy)"; echo x > {S}/c',
        'ln -s /tmp/a "{S}/b [1]"; echo x > {S}/c',
        'ln -s ../shared "notes/Proj {{old}}"; echo x > notes/a.md',
        'ln -s /tmp/a "{S}/b (copy)"; rm "{S}/b (copy)"',
        # A link's own guessed folder place isn't written through the link (`ln -sfn` re-points it).
        "ln -sfn {S}/m/x0 {S}/l; ln -sfn {S}/m/x1 {S}/l; echo x > /tmp/ok",
    ],
)
def test_the_second_reviews_false_denies_pass(vault: Path, home: Path, scratch: Path, form: str) -> None:
    command = _fill(form, H=home, S=scratch)
    assert _bash(vault, command) is None, command


def _passes(_path: str, _kind: object) -> None:
    return None


@pytest.mark.parametrize("steps", [1, 2, 4, 8])
def test_the_link_budget_refuses_a_command_it_runs_out_on(monkeypatch: pytest.MonkeyPatch, steps: int) -> None:
    from scout.kb import live_run

    monkeypatch.setattr(live_run, "MAX_LINK_STEPS", steps)
    command = "ln -s /a /tmp/s1 && cp /tmp/x /tmp/s1/y /tmp/s1/z /tmp/s1/w"
    assert run_escape(command, protect=_passes) == hook_paths.TOO_MANY


def test_the_record_cap_refuses_every_later_write(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import live_run

    monkeypatch.setattr(live_run, "MAX_LINK_RECORDS", 3)
    command = "ln -s /a /tmp/s1; ln -s /b /tmp/s2; ln -s /c /tmp/s3; echo x > /tmp/ok"
    assert run_escape(command, protect=_passes) == hook_paths.TOO_MANY


def test_a_link_made_inside_an_unpacked_folder_is_refused(vault: Path, scratch: Path) -> None:
    """With a gate the link itself is refused; without one the walk goes on past it, and the record refuses every
    later write."""
    from scout.kb import live_run

    command = f"tar -xf /tmp/a.tar -C {scratch}/q; ln -s /a {scratch}/q/sub/l"
    assert "unpacked" in _denied(_bash(vault, command))
    assert run_escape(f"{command}; echo x > /tmp/ok") is None
    assert live_run._STATE["link_refusal"] is not None


# Security review of #856, round 3.


@pytest.fixture(scope="module")
def huge(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder of 60,000 files, which a run could make before copying it."""
    root = tmp_path_factory.mktemp("huge") / "bigfolderx"
    root.mkdir()
    for i in range(60_000):
        (root / f"f{i}").touch()
    return root.resolve()


def test_a_loop_of_plain_copies_is_judged_at_once(vault: Path, home: Path, judge: _Judge) -> None:
    """R3-1: each copy crossed its destination's values with its source's (65,536 pairs a copy), so eight copies in
    a 256-value loop took 23 s. The operands go in step, and each pair counts against the link budget: one step a
    value a copy, where crossing spent 256 a value."""
    values = " ".join(f"a{i}" for i in range(256))
    copies = "; ".join(f"cp -R /tmp/s{n}/$f /tmp/d{n}/$f" for n in range(8))
    out, work = judge(f"for f in {values}; do {copies}; done; cp /tmp/x {home}/.zshrc")
    _denied(out)
    assert work.steps <= 2 * 256 * 8
    # More values check more paths than one call may (each copy's file and folder: 2 x 8 a value), as on main.
    eight = " ".join(f"a{i}" for i in range(8))
    out, work = judge(f"for f in {eight}; do {copies}; done; echo x > /tmp/ok")
    assert out is None
    assert work.steps <= 2 * 8 * 8


def test_one_huge_folder_spelled_many_ways_is_read_once(vault: Path, home: Path, huge: Path, judge: _Judge) -> None:
    """R3-2: the budget was counted only after a whole folder was listed, and the cache was keyed by spelling, so 256
    case spellings of a 60,000-file folder took 28 s. Entries count as they are read, and the cache is by inode: the
    scan lists the folder once and stops one entry past :data:`live_run.MAX_SCANNED_ENTRIES`."""
    from scout.kb import live_run

    spellings = " ".join(
        "".join(c.upper() if (i >> k) & 1 else c for k, c in enumerate("bigfolderx")) for i in range(256)
    )
    tail = f"cp /tmp/x {home}/.zshrc"
    for command in (
        f"cd {huge.parent}; for s in {spellings}; do cp -R $s /tmp/o; done; {tail}",
        f"cd {huge.parent}; cp -R {spellings} /tmp/o; {tail}",
    ):
        out, work = judge(command)
        _denied(out)
        assert work.listed(huge) == 1, command[:120]
        assert work.entries <= live_run.MAX_SCANNED_ENTRIES + 1, command[:120]


@pytest.mark.parametrize(
    "form",
    [
        # R3-3: a destination with a trailing slash is followed even with -n (BSD ln makes h/.zshrc in ~).
        "ln -s {H} {S}/h; ln -sfn /tmp/.zshrc {S}/h/",
        "ln -s {H} {S}/h; ln -sfn /tmp/.zshrc {S}/h/.",
        "ln -s {H} {S}/h; ln -sfn /tmp/.zshrc {S}/h//",
        "ln -s {H} {S}/h; ln -sfh /tmp/.zshrc {S}/h/",
        "ln -s {H} {S}/h; ln -snf /tmp/.zshrc {S}/h/",
        "ln -s {H} {S}/h; ln -s -f -n /tmp/.zshrc {S}/h/",
        "ln -s {H} {S}/h; ln -sfn -t {S}/h/ /tmp/.zshrc",
        # A quoted glob name doesn't hide the shell's glob on the same spelling.
        'ln -s /tmp/a "{S}/h*"; ln -s {H} {S}/hz; tee {S}/h*/.zshrc < /tmp/x',
        'ln -s /tmp/a "{S}/h?"; ln -s {H} {S}/hz; cp /tmp/x {S}/h?/.zshrc',
        # G-c: an extract that runs beside or before a write it follows in the text.
        "{{ sleep 1; cp /tmp/x {S}/q/l/settings.json; }} | tar -xf /tmp/a.tar -C {S}/q",
        "(sleep 1; cp /tmp/x {S}/q/l/settings.json) | tar -xf /tmp/a.tar -C {S}/q",
        "cp /tmp/x {S}/q/l/settings.json | tar -xf /tmp/a.tar -C {S}/q",
        "cat <(sleep 1; cp /tmp/x {S}/q/l/settings.json) <(tar -xf /tmp/a.tar -C {S}/q)",
        "eval 'whi''le true; do cp /tmp/x {S}/q/l/settings.json; tar -xf /tmp/a.tar -C {S}/q; done'",
        # G-b: a glob in the leading folder, against the link without macOS's /private.
        "ln -s {H} {S}/h; cp /tmp/x {G}/h/.zshrc",
        "tar -xf /tmp/a.tar -C {S}/q; cp /tmp/x {G}/q/l/settings.json",
    ],
)
def test_the_third_reviews_shapes_are_refused(vault: Path, home: Path, scratch: Path, form: str) -> None:
    spelled = str(scratch)
    if not spelled.startswith("/private/var/"):
        pytest.skip("the temporary folder isn't under /private/var here")
    globbed = Path("/v?r" + spelled[len("/private/var") :])
    _denied(_bash(vault, _fill(form, H=home, S=scratch, G=globbed)))


@pytest.mark.parametrize(
    "form",
    [
        # rsync from another host brings what it likes, links into ~ included.
        "rsync -a host:/src/ {S}/m/; cp /tmp/x {S}/m/l/settings.json",
        "rsync -a user@host:/src/ {S}/m/ && cp /tmp/x {S}/m/l/settings.json",
        "rsync -a -e ssh host:/src/ {S}/m/; cp /tmp/x {S}/m/l/settings.json",
        "rsync -a rsync://host/mod/ {S}/m/; cp /tmp/x {S}/m/l/settings.json",
        "rsync -az --delete host:src/ {S}/m; cp /tmp/x {S}/m/l/settings.json",
        # `|&` is one operator: the command after it is judged, and its pipeline runs at once.
        "cp /tmp/x {S}/q/l/settings.json |& tar -xf /tmp/a.tar -C {S}/q",
        "echo hi |& tar -xf /tmp/a.tar -C {H}",
        "echo hi |& cp /tmp/x {H}/.zshrc",
        # A later member of a pipeline, in a subshell or a brace group, still runs beside the earlier ones.
        "cp /tmp/x {S}/q/l/y | (tar -xf /tmp/a.tar -C {S}/q)",
        "cp /tmp/x {S}/q/l/y | {{ true; tar -xf /tmp/a.tar -C {S}/q; }}",
        "cp /tmp/x {S}/q/l/y | (true && tar -xf /tmp/a.tar -C {S}/q)",
    ],
)
def test_the_fourth_reviews_shapes_are_refused(vault: Path, home: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, _fill(form, H=home, S=scratch)))


@pytest.mark.parametrize(
    "form",
    [
        "rsync -a /tmp/src/ {S}/m/; cp /tmp/x {S}/m/l/settings.json",  # a local source is walked for links
        "rsync -a host:/src/ {S}/m/; cp /tmp/x {S}/other/y",
        "rsync -a {S}/m/ host:/dst/; cp /tmp/x {S}/m/l/y",  # to another host, not from one
        "scp -r host:/src {S}/m; cp /tmp/x {S}/n/y",
        "echo hi |& tee {S}/log",
        # A pipeline after the extract, or the extract first in one, runs in the text's order.
        "cp /tmp/x {S}/q/y; tar -xf /tmp/a.tar -C {S}/q 2>&1 | tail -5",
        "cp /tmp/x {S}/q/y && tar -xf /tmp/a.tar -C {S}/q && echo done | tail -1",
        "cp /tmp/x {S}/q/y | cat; tar -xf /tmp/a.tar -C {S}/q",
        "{{ cp /tmp/x {S}/q/y | cat; }}; tar -xf /tmp/a.tar -C {S}/q",
    ],
)
def test_the_fourth_reviews_passes(vault: Path, home: Path, scratch: Path, form: str) -> None:
    command = _fill(form, H=home, S=scratch)
    assert _bash(vault, command) is None, command


def test_a_xargs_or_find_exec_command_counts_as_running_out_of_order() -> None:
    from scout.kb import live_run

    assert live_run._runs_out_of_order(["xargs", "-I@", "sh", "-c", "x"])
    assert live_run._runs_out_of_order(["find", "/tmp", "-exec", "sh", "-c", "x", ";"])
    assert not live_run._runs_out_of_order(["find", "/tmp", "-name", "x"])
    assert not live_run._runs_out_of_order([])


def test_a_copy_past_the_link_budget_refuses_the_writes_after_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import live_run

    monkeypatch.setattr(live_run, "MAX_LINK_STEPS", 1)
    assert run_escape("mv /tmp/s1 /tmp/s2 /tmp/d; echo x > /tmp/ok", protect=_passes) == hook_paths.TOO_MANY


def test_a_copy_after_the_scan_budget_is_spent_is_unknown(
    monkeypatch: pytest.MonkeyPatch, vault: Path, code: Path, scratch: Path, nested: Path
) -> None:
    from scout.kb import live_run

    monkeypatch.setattr(live_run, "MAX_SCANNED_ENTRIES", 1)
    command = f"cp -R {nested} {scratch}/k; cp -R {code}/plain {scratch}/k2; cp /tmp/x {scratch}/k2/y"
    assert "unpacked" in _denied(_bash(vault, command))


def test_without_a_gate_a_relative_source_isnt_looked_for_on_disk() -> None:
    assert run_escape("ln -s /a /tmp/l; cp -R rel/a /tmp/x; echo x > /tmp/ok") is None
