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
from collections.abc import Iterator
from pathlib import Path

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


def test_links_that_point_inside_themselves_are_refused_at_once(vault: Path, home: Path, scratch: Path) -> None:
    """B1: each re-point of a link into itself multiplied the places a write was followed to, so eight of them held
    the hook past its 15 s timeout, which allows the call. The places one path is followed to are capped."""
    import time

    repoints = "; ".join(f"ln -sfn {scratch}/l/a{i} {scratch}/l" for i in range(8))
    for tail in (f"cp /tmp/x {scratch}/l/y; cp /tmp/x {home}/.zshrc", f"cp /tmp/x {scratch}/l/y"):
        start = time.monotonic()
        out = _bash(vault, f"{repoints}; {tail}")
        assert time.monotonic() - start < 3.0
        _denied(out)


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
        "ln -s {V} {S}/v && ls {S}/v/notes && rm {S}/v",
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


@pytest.fixture
def big(tmp_path: Path) -> Path:
    """A folder with more entries than a copy's source is looked through for links."""
    from scout.kb import live_run

    root = tmp_path / "big"
    root.mkdir()
    for i in range(live_run.MAX_SCANNED_ENTRIES + 1):
        (root / f"f{i}").touch()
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
