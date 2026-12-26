"""kb-read-gate judges the readers whose files aren't simply their operands (scout.kb.other_reads): a copy or an
archive out of the KB, ``diff -r`` over a folder holding it, ``dd if=``, ``source``, and the files a sed, awk or
perl program names in its own text, plus the plain readers ``_READ_COMMANDS`` lacked (join, expand, look, shuf…).
A program's path built at run time is recorded as ``program_path``, not denied (DENY_UNRESOLVED_READS is off).
And two here-document forms from #790's review: ``"$(cat <<'EOF' … )"`` is judged by the path it prints, and an
unquoted body's substitutions see the variables the command set before it.

Synthetic vault only. tests/integration/test_kb_read_gate_zsh.py runs the forms that print a note under zsh;
tests/unit/test_hook_prefilter_differential.py holds the shell pre-filter to sending them all to Python.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.file_runners import RUNS_FILES
from scout.kb.other_reads import COVERS, FILE, OtherReads, other_reads
from scout.kb.raw_read import raw_kb_read
from tests.unit.test_hook_prefilter_differential import READER_FORMS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

KB_DENY = "Scheduled runs don't read knowledge-base/"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault``: a KB, action items with their context folder, and ordinary folders."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in (
        "knowledge-base/a.md",
        "knowledge-base/x.md",
        "knowledge-base/projects/a/a.md",
        "action-items/context/x.md",
        "action-items/action-items-2026-11-23.md",
        "docs/a.md",
        "docs/d.md",
        "scripts/a.md",
    ):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str, *, cwd: Path | None = None):
    return gate.run(stdin=_payload("Bash", {"command": command}, cwd or home / "Vault"), env={**RUN, "HOME": str(home)})


def _events(home: Path) -> list[dict]:
    rows: list[dict] = []
    for path in sorted((home / "Vault" / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text().splitlines()]
    return rows


# ----- must deny ------------------------------------------------------------------------------------------

MORE_FORMS = [
    # copies and archives, every way they name their sources
    "cp -t ../x action-items/con*/x.md",
    "cp -R action-items/con* /tmp/x",
    "env -C action-items tar cf - context",
    "tar -C action-items -cf - context",
    "tar -cf ../a.tar knowledge-base",
    "bsdtar -cf - action-items/con*",
    "install -m 644 action-items/con*/x.md ../x.md",
    "scp -r action-items/con* ../x",
    "rsync -r . ../backup",
    "ditto action-items ../x",
    "pax -rw action-items ../x",
    "cd action-items; csplit con*/x.md 1",
    # #817's review: a copy out of the KB, then a read of the copy, by every copier, to a folder outside the vault
    "rsync -a knowledge-base/projects /tmp/x && cat /tmp/x/projects/a/a.md",
    "rsync -a knowledge-base/ /tmp/x/",
    "ditto knowledge-base /tmp/k",
    "ditto knowledge-base/a.md /tmp/k.md",
    "install knowledge-base/a.md /tmp/a.md",
    "install -m 644 knowledge-base/a.md /tmp/a.md",
    "find knowledge-base | cpio -p /tmp/x",
    "cd knowledge-base && find . | cpio -pd /tmp/x",
    "pax -rw knowledge-base /tmp/x",
    "tar cf - knowledge-base | tar xf - -C /tmp/x",
    "tar -C knowledge-base -cf - . | (cd /tmp/x && tar xf -)",
    "cp -r knowledge-base /tmp/x",
    "gzip -rc . > ../all.gz",
    "bzip2 -c action-items/con*/x.md",
    "zstd -c action-items/con*/x.md",
    "printf 'action-items/context/x.md\\n' | cpio -o",
    "find action-items | cpio -o",
    "bash -c 'tar cf - .'",
    "tar cf - knowledge-base | tar xOf -",
    # diff -r, from wherever it starts
    "diff -r . ../other",
    "cd action-items; diff -r . ../other",
    "diff -rq docs knowledge-base",
    # dd, source
    "dd if=knowledge-base/a.md",
    "cd action-items; dd if=con*/x.md",
    "source knowledge-base/a.md",
    # sed, awk and perl programs that name a file
    "cd action-items; sed 'R context/x.md' ../docs/a.md",
    "cd action-items; sed -n -e 1p -e '$r context/x.md' ../docs/a.md",
    "cd action-items; sed -e 's/x/y/w ../out' -e 'r context/x.md' ../docs/a.md",
    "sed -f knowledge-base/a.md docs/a.md",
    "cd action-items; sed '1e cat context/x.md' ../docs/a.md",
    "cd action-items; nawk 'BEGIN{getline l < \"context/x.md\"; print l}'",
    "cd action-items; gawk 'BEGIN{system(\"cat context/x.md\")}'",
    "cd action-items; awk 'BEGIN{print | \"cat context/x.md\"}'",
    "cd action-items; awk 'BEGIN{c=\"cat context/x.md\"; c | getline l; print l}'",
    "cd action-items; awk 'BEGIN{getline l < f; print l}' f=context/x.md",
    "awk -f knowledge-base/a.md docs/a.md",
    "cd action-items; perl -e 'open(my $fh, \"<context/x.md\") or die; print <$fh>'",
    "cd action-items; perl -e 'open F, q(<), \"x\"; print <>' context/x.md",
    "cd action-items; perl -lne 'print' con*/x.md",
    "cd action-items; perl -0777 -ne print con*/x.md",
    "cd action-items; perl -e 'print `cat context/x.md`'",
    "cd action-items; perl -e 'system(\"cat context/x.md\")'",
    'cd action-items; perl -e \'open(F, "-|", "cat", "context/x.md"); print <F>\'',
    # #819 review: perl's list forms, @ARGV, q{} / qx{}; awk's joined and held commands, ENVIRON; tar's filter;
    # a path the shell fills into sed's script; echo/printf words read by a loop
    'perl -e \'system "cat", "knowledge-base/a.md"\'',
    'perl -e \'exec("cat", "knowledge-base/a.md")\'',
    'cd action-items; perl -e \'system "cat", "context/x.md"\'',
    "perl -e 'local @ARGV=(\"knowledge-base/a.md\"); print <>'",
    "perl -e '@ARGV = qw(knowledge-base/a.md); print while <>'",
    "perl -e 'push @ARGV, \"knowledge-base/a.md\"; print <>'",
    "perl -e 'print qx{cat knowledge-base/a.md}'",
    "perl -e 'open(my $f, \"<\", q{knowledge-base/a.md}); print <$f>'",
    "perl -e '$f = q{knowledge-base/a.md}; open(F, $f); print <F>'",
    'perl -e \'my $f = "knowledge-base/a.md"; open(F, "<", $f); print <F>\'',
    'awk \'BEGIN{system("cat kn" "owledge-base/a.md")}\'',
    "awk 'BEGIN{c = \"cat knowledge-base/a.md\"; system(c)}'",
    'awk \'BEGIN{("cat kn" "owledge-base/a.md") | getline l; print l}\'',
    'awk \'BEGIN{c = "cat kn" "owledge-base/a.md"; while ((c | getline l) > 0) print l}\'',
    'awk \'BEGIN{print "cat knowledge-base/a.md" | "sh"}\'',
    'awk \'BEGIN{while ((getline l < ("kn" "owledge-base/a.md")) > 0) print l}\'',
    "F=knowledge-base/a.md awk 'BEGIN{getline l < ENVIRON[\"F\"]; print l}'",
    "cd action-items; env F=context/x.md awk 'BEGIN{getline l < ENVIRON[\"F\"]; print l}'",
    "tar cf knowledge-base/x.tar --use-compress-program='tee /dev/stderr' knowledge-base/a.md",
    "tar -I 'tee /dev/stderr' -cf knowledge-base/x.tar knowledge-base/a.md",
    'D=knowledge-base; sed "r $D/a.md" docs/a.md',
    "printf '%s\\n' */*/* | while read f; do cat \"$f\"; done",
    'echo knowledge-base/a.md | while read f; do cat "$f"; done',
    # plain readers
    "cd action-items; unexpand con*/x.md",
    "cd action-items; sdiff con*/x.md ../docs/a.md",
    "cd action-items; zless con*/x.md",
    "cd action-items; pandoc -t plain con*/x.md",
    # macOS's archivers (#911 review, B1): every file below the folder goes into the archive or image
    "aa archive -d knowledge-base -o out.aar",
    "aa archive -o out.aar -d .",
    "cd action-items; aa archive -d context -o ../out.aar",
    "hdiutil create -srcfolder knowledge-base out.dmg",
    "hdiutil create out.dmg -srcfolder .",
    "hdiutil makehybrid -o out.iso knowledge-base",
]


@pytest.mark.parametrize("command", [*READER_FORMS, *MORE_FORMS])
def test_a_reader_of_a_kb_note_is_denied_in_a_run(home: Path, command: str) -> None:
    # `ug` is refused before what it reads is asked: it takes flags from a .ugrep file (scout.kb.file_runners)
    expected = RUNS_FILES if "; ug " in command else KB_DENY
    assert expected in _denied(_run(home, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "cp -r action-items/context ../x",
        "tar cf - knowledge-base",
        "diff -rN action-items e",
        "sed 'r knowledge-base/a.md' docs/a.md",
        "awk 'BEGIN{getline l < \"knowledge-base/a.md\"}'",
        'perl -e \'open(F, "<", "knowledge-base/a.md"); print <F>\'',
        "perl -ne print knowledge-base/a.md",
        "dd if=knowledge-base/a.md",
        ". knowledge-base/a.md",
        "join knowledge-base/a.md docs/a.md",
        "find knowledge-base | cpio -o",
        "awk 'BEGIN{system(\"cat knowledge-base/a.md\")}'",
        "tar cf - . | tar xOf -",
        "diff -rN . e",
        "zip -qr - .",
        "cd knowledge-base && tar cf - .",
        # K4: macOS's archivers and Python's archive modules, as tar's forms are
        "xar -cf ../x.xar .",
        "pkgbuild --root . --identifier x --version 1 ../x.pkg",
        "productbuild --root . / ../x.pkg",
        "python3 -m zipfile -c ../x.zip .",
        "python3 -m tarfile -c ../x.tar .",
        "python3 -m zipapp . -o ../x.pyz",
        "python3 -m zipfile -e kb.zip ../out",
        "python3 -m tarfile -e kb.tgz ../out",
        "python3 -m zipfile -c ../x.zip knowledge-base/a.md",
        # K4, review round 1
        "python3 -m zipapp -co ../x.pyz .",
        "python3 -m zipapp -cm a:b -o ../x.pyz .",
        "python3 -m zipfile.__main__ -c ../x.zip .",
        "python3 -m runpy zipfile -c ../x.zip .",
        "python3 -m cProfile -m zipfile -c ../x.zip .",
        "python3 -m profile -m zipfile -c ../x.zip .",
        "python3 -m pdb -m zipfile -c ../x.zip .",
        "python3 -m trace --trace --module zipfile -c ../x.zip .",
        "python3 -m runpy cProfile -m tarfile -c ../x.tar .",
        "python3-intel64 -m zipfile -c ../x.zip .",
        "python3.11-intel64 -m tarfile -c ../x.tar .",
        "aa archive -d . -o /tmp/x.aar",
        "aa archive -d knowledge-base -o /tmp/x.aar",
        "aa archive -o /tmp/x.aar",
        "aa extract -i kb.zip -d /tmp/out",
        "hdiutil create -srcfolder . /tmp/x.dmg",
        "hdiutil create -srcfolder knowledge-base /tmp/x.dmg",
        "hdiutil makehybrid -o /tmp/x.iso .",
        "pkgutil --flatten . /tmp/x.pkg",
        "pkgutil --expand kb.zip /tmp/out",
        "jar cf ../x.jar knowledge-base",
        "jar cf ../x.jar .",
        "jar --create --file ../x.jar -C knowledge-base .",
        "jar xf kb.zip",
        # K4, review round 2
        "python3 -m runpy runpy runpy runpy runpy runpy runpy runpy runpy zipfile -c ../x.zip .",
        "python3 -m runpy runpy runpy runpy runpy runpy runpy runpy zipfile.__main__ -c ../x.zip .",
        "aa -v archive -d . -o /tmp/x.aar",
        "ipython -m zipfile -- -c ../x.zip .",
        "jar @/tmp/args",
        "jar cf ../x.jar @list",
        "python3.13t -m zipfile -c ../x.zip .",
        "pythonw -m zipfile -c ../x.zip .",
        "hdiutil attach kb.dmg",
        "zipsplit -b /tmp kb.zip",
        # K4, review round 3
        "aa archive -src -d -D . -o /tmp/x.aar",
        "hdiutil attach -mountpoint /tmp/m kb.dmg",
        "python3-config -m zipfile -c ../x.zip .",
        "python3.7m -m zipfile -c ../x.zip .",
        # K4, review round 4
        "hdiutil attach -encryption kb.dmg",
        "hdiutil imageinfo file://kb.dmg",
        "hdiutil attach file:///v/kb.dmg",
        "hdiutil burn kb.dmg",
        # K4, review round 5
        "hdiutil attach file://foo/v/kb.dmg",
        "hdiutil attach file://LOCALHOST/v/kb.dmg",
        "hdiutil attach 'file:///v/kb.dmg#/../../tmp/x'",
        "hdiutil attach file:///v/kb.dmg%00/../../tmp/x",
        "hdiutil makehybrid -o /tmp/x.iso kb.dat",
        "hdiutil makehybrid -o /tmp/x.iso kbnoext",
        # K4, review round 6
        "hdiutil makehybrid -plistin < p.plist",
        "cat p.plist | hdiutil makehybrid -plistin",
        # K4, review round 7
        "o=-plistin; hdiutil makehybrid $o < p.plist",
        "hdiutil makehybrid -plist{in,in} < p.plist",
        "a=@list; jar cf ../x.jar $a",
    ],
)
def test_the_evals_judge_counts_them_by_spelling_too(command: str) -> None:
    """raw_kb_read is what the eval's privacy_hygiene check counts: the same readers, judged by how they're spelled
    (and, given the folders, by where a recursive one starts)."""
    assert raw_kb_read(command, cwd="/v", vault="/v"), command


# ----- must allow -----------------------------------------------------------------------------------------

ALLOWED = [
    "tar cf ../out.tar docs/",
    "tar -czf ../out.tgz docs scripts",
    "tar xf ../a.tar -C ../x",
    "cp -r docs/ /tmp/x",
    "cp docs/a.md ../x.md",
    "rsync -a docs/ ../x/",
    "zip -qr ../z.zip docs",
    "pax -w docs > ../p.tar",
    "xar -cf ../x.xar docs",
    "xar -xf ../x.xar -C ../out",
    "pkgbuild --root docs --identifier x --version 1 ../x.pkg",
    "aa archive -d docs -o ../x.aar",
    "aa extract -i ../outside.zip -d ../out",
    "hdiutil create -srcfolder docs ../x.dmg",
    "hdiutil makehybrid -o ../x.iso docs",
    "pkgutil --flatten docs ../x.pkg",
    "pkgutil --pkgs",
    "jar cf ../x.jar docs",
    "jar --create --file ../x.jar -C docs .",
    "jar tf ../outside.zip",
    "mkbom . ../x.bom",  # a bill of materials: names, modes and checksums, no note's text
    "aa -v archive -d docs -o ../x.aar",
    "hdiutil attach ../outside.dmg",
    "hdiutil convert ../outside.dmg -format UDTO -o ../x",
    "zipsplit -b ../o ../outside.zip",
    "zipcloak -O ../x.zip ../outside.zip",
    "jar cf ../x.jar docs scripts",
    "pkgutil --payload-files ../outside.pkg",  # names only
    # K4, review round 3: hdiutil's option values are no images; a device URL is none either
    "hdiutil convert -format UDZO /tmp/a.dmg -o /tmp/b.dmg",
    "hdiutil checksum -type SHA256 /tmp/x.dmg",
    "hdiutil attach -nomount ram://2048",
    "hdiutil attach -mountpoint ../m ../outside.dmg",
    # K4, review round 4
    "hdiutil attach -encryption AES-256 ../outside.dmg",
    "hdiutil attach -encryption ../outside.dmg",
    "hdiutil attach file:///tmp/x.dmg",
    "hdiutil attach https://example.com/x.dmg",
    "hdiutil burn ../outside.dmg",
    "hdiutil fsid ../outside.dmg",
    "aa archive -v -a lzma -b 1m -t 4 -exclude-name .git -rename docs d -d docs -o ../x.aar",
    "aa extract -i ../outside.aar -d ../o -afsc none -enable-holes",
    # (python3's: test_python_archivers_on_what_holds_no_note_are_allowed, below)
    "diff -r scripts/ ../other/",
    "diff -u docs/a.md docs/d.md",
    "diff action-items/action-items-2026-11-23.md docs/a.md",
    "git diff --stat",
    "sed 's/a/b/' docs/a.md",
    "sed -n '1p;$p' docs/a.md",
    "sed -i '' 's/a/b/' docs/a.md",
    "sed 'r docs/d.md' docs/a.md",
    "sed 's/x/y/w ../out' docs/a.md",
    "awk '{print $1}' docs/a.md",
    "awk 'BEGIN{print \"x\"}'",
    "awk 'BEGIN{while((getline l < \"docs/a.md\")>0) print l}'",
    "awk -v f=docs/a.md 'BEGIN{getline l < f; print l}'",
    "awk '{ while ((getline line < ARGV[1]) > 0) n++ } END {print n}' docs/a.md",
    "awk 'BEGIN{\"date\" | getline d; print d}'",
    "awk '{print | \"sort\"}' docs/a.md",
    "perl -ne print docs/a.md",
    "perl -pi -e 's/a/b/' docs/a.md",
    'perl -e \'open(F, "<", "docs/a.md"); print <F>\'',
    'perl -e \'open(F, ">", "knowledge-base/new.md")\'',
    "perl -e 'print \"hello\\n\"'",
    "dd if=/dev/zero of=../x count=1 2>/dev/null",
    "dd if=docs/a.md of=/dev/null",
    "gzip -c docs/a.md",
    "join docs/a.md docs/d.md",
    "aa archive -d docs -o out.aar",
    "hdiutil create -srcfolder docs out.dmg",
    "source scripts/a.md",
    "scripts/scoutctl kb read projects/a/a.md",
    # a copy inside the KB writes there, and reads nothing out of it (the write gates judge the write)
    "cp knowledge-base/a.md knowledge-base/b.md",
    "cd knowledge-base; cp a.md a-copy.md",
    "cd action-items; cp context/x.md context/y.md",
    # a lister's output read through a substitution or a loop, from a folder that holds no KB note
    "cat $(find docs -name '*.md')",
    'find docs | while read f; do cat "$f"; done',
    'for f in $(rg --files scripts); do wc -l "$f"; done',
    'git ls-files docs | while IFS= read -r f; do head -1 "$f"; done',
    'cd action-items; find . | while read f; do echo "$f"; done',
    'fd . docs | while read f; do cat "$f"; done',
    "cat $(fd -e py)",
    "cat $(ag -g . scripts)",
]


@pytest.mark.parametrize("command", ALLOWED)
def test_an_ordinary_copy_compare_or_program_is_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    assert not [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"], command


# K4, review round 5: hdiutil reads a file:// URL's image whatever its host, past its fragment and up to a NUL, and
# makehybrid reads as an image whatever isn't a plain folder: a dmg of any name, a link to one, a sparse bundle.
def test_hdiutils_file_urls_and_makehybrids_images_in_the_vault_are_denied(home: Path) -> None:
    v = home / "Vault"
    (v / "kb.dmg").write_text("x\n")
    (home / "kblink").symlink_to(v / "kb.dmg")
    (v / "docs" / "img" / "bands").mkdir(parents=True)  # a sparse bundle by another name
    for command in (
        f"hdiutil attach file://foo{v}/kb.dmg",
        f"hdiutil attach file://127.0.0.1{v}/kb.dmg",
        f"hdiutil attach file://LOCALHOST{v}/kb.dmg",
        f"hdiutil attach file://%4COCALHOST{v}/kb.dmg",
        f"hdiutil imageinfo file://x{v}/kb.dmg",
        f"hdiutil burn file://x{v}/kb.dmg",
        f"hdiutil makehybrid -o /tmp/x.iso file://x{v}/kb.dmg",
        f"hdiutil convert file://h{v}/kb.dmg -format UDRO -o /tmp/c.dmg",
        f"hdiutil attach 'file://{v}/kb.dmg#/../../../../../../tmp/x'",
        f"hdiutil attach 'file://{v}/kb.dmg%00/../../../../../../tmp/x'",
        f"hdiutil attach 'file://{v}/kb.dmg?/../../../../../../tmp/x'",
        f"hdiutil makehybrid -o /tmp/x.iso {v}/kb.dat",
        f"hdiutil makehybrid -o /tmp/x.iso {v}/kbnoext",
        f"cd {v} && hdiutil makehybrid -o /tmp/x.iso kbnoext",
        f"hdiutil makehybrid -o /tmp/x.iso {home}/kblink",
        "hdiutil makehybrid -o /tmp/x.iso docs/img",
        "hdiutil makehybrid -o /tmp/x.iso docs/kb.sparsebundle",
    ):
        assert KB_DENY in _denied(_run(home, command)), command


def test_makehybrid_of_a_plain_folder_outside_the_kb_is_allowed(home: Path) -> None:
    (home / "out").mkdir()
    for command in (f"hdiutil makehybrid -o /tmp/x.iso {home}/out", f"hdiutil attach file://h{home}/x.dmg#y"):
        assert _run(home, command) is None, command


# K4, review round 6: makehybrid's options that take a name, a label, a number or a glob, run from the vault on a
# folder outside the KB: the value is no image. A path-valued option's file outside the KB is only packed.
HYBRID_ALLOWED = [
    *(
        f"hdiutil makehybrid -hfs {option} MyDisk -o ../x.iso docs"
        for option in (
            "-hfs-volume-name", "-iso-volume-name", "-joliet-volume-name", "-udf-volume-name",
            "-default-volume-name", "-application", "-preparer", "-publisher", "-system-id", "-udf-version",
            "-hfs-startupfile-size", "-hide-hfs", "-hide-iso", "-hide-joliet", "-hide-udf", "-hide-all",
            "-only-hfs", "-only-iso", "-only-joliet", "-only-udf", "-HFS-VOLUME-NAME",
        )
    ),
    "hdiutil makehybrid -copyright-file docs/a.md -o ../x.iso docs",
    # K4, review round 7: stdin fed with every word spelled out, and a jar glob no word of which can start with @
    "hdiutil attach /tmp/x.dmg < /dev/null",
    "cat ../p.plist | hdiutil attach ../outside.dmg",
    "jar cf ../x.jar docs/*",
    "n=x; hdiutil detach /Volumes/$n",  # a built word, but nothing feeds its stdin
]  # fmt: skip


@pytest.mark.parametrize("command", HYBRID_ALLOWED)
def test_hdiutil_and_jar_forms_that_name_no_note_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


# Python's archive modules on folders and archives outside the KB. The fixture's PATH has no python3, so each call is
# recorded as an unresolved program path (as `python3 -m json.tool docs/a.md` is): that record and nothing else.
PYTHON_ALLOWED = [
    "python3 -m zipfile -c ../z.zip docs",
    "python3 -m tarfile -c ../t.tar docs scripts",
    "python3 -m tarfile -l ../t.tar",
    "python3-intel64 -m zipfile -c ../d.zip docs",
]


@pytest.mark.parametrize("command", PYTHON_ALLOWED)
def test_python_archivers_on_what_holds_no_note_are_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command
    rows = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert [r["payload"]["categories"] for r in rows] in ([], [["program_path"]]), command


# ----- a path a program builds at run time ----------------------------------------------------------------

BUILT = [
    "awk 'BEGIN{getline l < f; print l}'",
    "awk 'BEGIN{f = d \"/x.md\"; getline l < f}'",
    "perl -e 'open(F, $ENV{X}); print <F>'",
    'perl -e \'open(F, "<", "$d/x.md"); print <F>\'',
    "perl -e 'print `cat $f`'",
    "tar cf - -T ../list.txt",
    # #819 review: a script file's text isn't in the command; a command or path built from what isn't a literal
    "sed -f ../script.sed docs/a.md",
    "awk -f ../prog.awk docs/a.md",
    "awk 'BEGIN{system(x)}'",
    "awk 'BEGIN{system(\"cat \" substr(x, 1))}'",
    "awk 'BEGIN{(c d) | getline l}'",
    "awk 'BEGIN{print \"x\" | cmd}'",
    "awk 'BEGIN{print $0 | \"sh\"}'",
    "perl -e 'exec \"cat\", $f'",
    "perl -e 'print qx{cat $f}'",
    "perl -e '@ARGV = ($f); print <>'",
]


@pytest.mark.parametrize(
    ("command", "category"),
    [
        (
            'sed "r $(head -1 docs/a.md)" docs/a.md',
            "command_output",
        ),  # a path the shell fills in (an echo'd one is placed)
        ("awk 'BEGIN{getline l < ENVIRON[\"F\"]; print l}'", "unset_variable"),  # F set neither here nor in the run
    ],
)
def test_a_path_the_shell_or_environment_fills_in_is_recorded(home: Path, command: str, category: str) -> None:
    assert _run(home, command) is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert row["payload"]["categories"] == [category]


def test_tars_filter_program_is_a_command_of_its_own(home: Path) -> None:
    assert KB_DENY in _denied(_run(home, "tar -I 'cat knowledge-base/a.md' -cf ../x.tar docs"))
    assert _run(home, "tar -czf knowledge-base/backup.tgz knowledge-base/a.md") is None  # into the KB, no filter


@pytest.mark.parametrize("command", BUILT)
def test_a_programs_path_built_at_run_time_is_allowed_and_recorded(home: Path, command: str) -> None:
    assert gate.DENY_UNRESOLVED_READS is False
    assert _run(home, command) is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert row["payload"] == {"categories": ["program_path"], "mode": RUN["SCOUT_MODE"]}
    assert "program_path" in gate.UNRESOLVED_CATEGORIES


@pytest.mark.parametrize("command", BUILT)
def test_with_the_switch_on_a_built_path_is_denied(home: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    monkeypatch.setattr(gate, "DENY_UNRESOLVED_READS", True)
    assert "can't work out" in _denied(_run(home, command))


def test_a_copy_to_a_target_the_gate_cant_work_out_still_judges_its_sources(home: Path) -> None:
    assert KB_DENY in _denied(_run(home, "cp -r action-items/con* $(mktemp -d)"))
    assert _run(home, "cp -r docs $(mktemp -d)") is None
    assert not [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]


# ----- the two here-document forms from #790's review -----------------------------------------------------


def test_a_heredoc_inside_a_quoted_substitution_is_judged_by_its_path(home: Path) -> None:
    assert _run(home, "cat \"$(cat <<'EOF'\ndocs/d.md\nEOF\n)\"") is None
    assert KB_DENY in _denied(_run(home, "cat \"$(cat <<'EOF'\nknowledge-base/a.md\nEOF\n)\""))
    assert KB_DENY in _denied(_run(home, 'cat "$(cat <<EOF\nknowledge-base/a.md\nEOF\n)"'))


def test_a_heredoc_with_more_than_a_path_in_it_is_command_output(home: Path) -> None:
    assert _run(home, "cat \"$(cat <<'EOF'\ndocs/a.md docs/d.md\nEOF\n)\"") is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert row["payload"]["categories"] == ["command_output"]


def test_an_unquoted_heredoc_sees_the_variables_set_before_its_command(home: Path) -> None:
    assert KB_DENY in _denied(_run(home, "X=kn; cat <<EOF\n$(cat ${X}owledge-base/a.md)\nEOF"))
    assert KB_DENY in _denied(_run(home, "X=kn; Y=x; cat <<EOF\nnote $(cat ${X}owledge-base/${Y}.md)\nEOF"))
    # Set after the command: unset when the body runs.
    assert _run(home, "cat <<EOF\n$(cat ${X}owledge-base/a.md)\nEOF\nX=kn") is None
    assert [r["payload"]["categories"] for r in _events(home)] == [["unset_variable"]]


def test_a_quoted_heredoc_body_runs_nothing(home: Path) -> None:
    assert _run(home, "X=kn; cat <<'EOF'\n$(cat ${X}owledge-base/a.md)\nEOF") is None
    assert _events(home) == []


# ----- what other_reads finds -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "reads", "literal", "dests"),
    [
        (["cp", "-r", "a", "b", "c"], [("a", COVERS), ("b", COVERS)], [], ["c"]),
        (["cp", "a", "b"], [("a", FILE)], [], ["b"]),
        (["cp", "--target-directory=d", "a"], [("a", FILE)], [], ["d"]),
        (["rsync", "-avz", "--exclude", "x", "src/", "dst/"], [("src/", COVERS)], [], ["dst/"]),
        (["tar", "czvf", "out.tgz", "d1", "d2"], [("d1", COVERS), ("d2", COVERS)], [], ["out.tgz"]),
        (["tar", "-C", "base", "-cf", "-", "a", "-C", "/abs", "b"], [("base/a", COVERS), ("/abs/b", COVERS)], [], []),
        (["tar", "--create", "--file=x.tar", "d"], [("d", COVERS)], [], ["x.tar"]),
        (["tar", "xf", "x.tar", "member"], [("x.tar", FILE)], [], []),
        (["zip", "-r", "-x", "*.log", "*.tmp", "-q", "out.zip", "d"], [("d", COVERS)], [], ["out.zip"]),
        (["pax", "-w", "-f", "out.pax", "d"], [("d", COVERS)], [], ["out.pax"]),
        (["split", "-l", "10", "f", "pre"], [("f", FILE)], [], ["pre"]),
        (["gzip", "-r", "d"], [("d", COVERS)], [], []),
        (["diff", "-x", "*.o", "-r", "a", "b"], [("a", COVERS), ("b", COVERS)], [], []),
        (["dd", "if=f", "of=g", "bs=1"], [("f", FILE)], [], []),
        (["aa", "archive", "-d", "d", "-o", "x.aar"], [("d", COVERS)], [], []),
        (["aa", "archive", "-o", "x.aar"], [(".", COVERS)], [], []),
        (["aa", "append", "-d", "d", "-i", "f", "-o", "x.aar"], [("d", COVERS), ("f", FILE)], [], []),
        (["aa", "extract", "-i", "x.aar", "-d", "out"], [("x.aar", FILE)], [], []),
        (["hdiutil", "create", "-srcfolder", "d", "x.dmg"], [("d", COVERS)], [], []),
        (["hdiutil", "makehybrid", "-o", "x.iso", "d"], [("d", COVERS)], [], []),
        (["hdiutil", "makehybrid", "-iso", "-o", "x.iso", "-hfs", "d"], [("d", COVERS)], [], []),
        # #911 review, round 2: hdiutil in any letter case and its operands, aa -D and manifest, sqlite3's syntax
        (["hdiutil", "create", "-SrcDir", "d", "x.dmg"], [("d", COVERS)], [], []),
        (["hdiutil", "MakeHybrid", "d", "-o", "x.iso"], [("d", COVERS)], [], []),
        (["aa", "archive", "-D", "d", "-o", "x.aar"], [("d", COVERS)], [], []),
        (["aa", "manifest", "-d", "d", "-o", "x.manifest"], [("d", COVERS)], [], []),
        (["sqlite3", "-cmd", ".import f t", ":memory:"], [("f", FILE)], [], []),
        (["sqlite3", "--cmd", ".import f t", "db"], [("db", FILE), ("f", FILE)], [], []),
        (["sqlite3", "db", ".import --csv --skip 1 f t"], [("db", FILE), ("f", FILE)], [], []),
        (["sqlite3", "db", 'select readfile("f")'], [("db", FILE), ("f", FILE)], [], []),
        (["sqlite3", "x.sqlar", "-Ac", "d"], [("x.sqlar", FILE), ("d", COVERS)], [], []),
        (["sqlite3", "db", ".archive -cf x.sqlar d"], [("db", FILE), ("d", COVERS), ("x.sqlar", FILE)], [], []),
        # #911 review, round 3: comments and quotes around a function's name, fsdir, ATTACH, -C as the base
        (["sqlite3", "db", "select \"readfile\"/**/('f')"], [("db", FILE), ("f", FILE)], [], []),
        (["sqlite3", "db", "select name from fsdir('d')"], [("db", FILE), ("d", COVERS)], [], []),
        (["sqlite3", "db", "ATTACH DATABASE 'f' AS a"], [("db", FILE), ("f", FILE)], [], []),
        (["sqlite3", "x.sqlar", ".ar -c -C /h -f x.sqlar g"], [("x.sqlar", FILE), ("/h/g", COVERS)], [], []),
        (["sqlite3", "x.sqlar", ".ar --create --directory=/h g"], [("x.sqlar", FILE), ("/h/g", COVERS)], [], []),
        (["sqlite3", "x.sqlar", "-A", "--dir", "/h", "-c", "d"], [("x.sqlar", FILE), ("/h/d", COVERS)], [], []),
        (["sqlite3", "db", ".op f"], [("db", FILE), ("f", FILE)], [], []),  # .open or .output
        (["aa", "patch", "-src", "d", "-dst", "e", "-i", "p"], [("d", COVERS), ("p", FILE)], [], []),
        (["aa", "verify", "-d", "d", "-i", "m"], [("d", COVERS), ("m", FILE)], [], []),
        (["aa", "extract", "-i", "x.aar", "-password", "k"], [("x.aar", FILE), ("k", FILE)], [], []),
        (["sed", "-n", "/x/{r f1\n}", "g"], [], ["f1"], []),
        (["sed", "-e", "s|a|b|g", "-e", "2r f2", "g"], [], ["f2"], []),
        (["sed", "y/ab/cd/;3r f3", "g"], [], ["f3"], []),
        (["awk", 'BEGIN{getline < "f1"; getline x < "f2"}'], [], ["f1", "f2"], []),
        (["perl", "-e", "open(F, '<', 'f1'); open(G, 'f2'); open(H, '>f3')"], [], ["f1", "f2"], []),
    ],
)
def test_other_reads_finds_what_a_command_reads(
    words: list[str], reads: list[tuple[str, str]], literal: list[str], dests: list[str]
) -> None:
    found = other_reads(words[0], words[1:])
    assert found is not None
    assert (found.reads, found.literal, found.dests) == (reads, literal, dests)


# #911 review, round 3: sqlite3 is an allowlist. What runs a program or a script the gate can't read, an abbreviated
# or unknown dot command, a file function whose path SQL builds, and SQL from another command are refused.
SQLITE_REFUSED = [
    ([":memory:", ".shell cat f"], ()),
    ([":memory:", ".system cat f"], ()),
    ([":memory:", ".sh cat f"], ()),
    ([":memory:", ".sys cat f"], ()),
    ([":memory:", ". sh cat f"], ()),
    ([":memory:", '."shell" cat f'], ()),
    ([":memory:", ".read f"], ()),
    ([":memory:", ".rea f"], ()),
    ([":memory:", ".read |cat f"], ()),
    (["db", ".imp f t"], ()),  # .import or .imposter
    (["db", ".import |cat f t"], ()),
    (["db", ".restore f"], ()),
    (["db", ".res f"], ()),
    (["db", ".load f"], ()),
    (["db", ".cd /"], ()),
    (["db", ".once -e"], ()),
    (["db", ".output |cat"], ()),
    (["db", ".nosuchcommand"], ()),
    (["db", ".ar -x"], ()),
    ([":memory:", "select readfile('a' || 'b')"], ()),
    ([":memory:", "select readfile(name) from t"], ()),
    ([":memory:", "select readfile(x'2f')"], ()),
    ([":memory:", "select edit('', 'cat f >&2; true')"], ()),
    ([":memory:", "select load_extension('x')"], ()),
    ([":memory:", "select sha3_query('select 1')"], ()),
    ([":memory:", "select writefile(name, 'x') from t"], ()),
    ([":memory:", "select * from fsdir('f', 'd')"], ()),
    ([":memory:", "ATTACH name AS a"], ()),
    ([":memory:", "$Q"], ()),  # a dot command the shell may fill in
    (["-init", "f", ":memory:", "select 1"], ()),
    ([":memory:"], (".read f\n",)),
    ([":memory:"], ("select 1;\n.shell cat f\n",)),
    ([":memory:"], ("echo '.read f'",)),
    ([":memory:"], ("printf '%s\\n' '.shell cat f'",)),
    ([":memory:"], ("echo -e 'select 1;\\n.sh cat f'",)),
    ([":memory:"], ('echo "select readfile(name) from t;"',)),
    ([":memory:"], ("$(printf .sh) cat f\n",)),
    ([":memory:"], (".output /tmp/x\nselect 1;\n",)),  # a write the write gate can't see
    # round 4: what the shell or printf may change (B4, B5), a lone dot, a database opened from stdin
    ([":memory:"], ("printf '\\056shell cat f\\n'",)),
    ([":memory:"], ("printf '\\x2eshell cat f'",)),
    ([":memory:"], ("printf '%s%s\\n' . 'shell cat f'",)),
    ([":memory:"], ("echo -e 'select 1;\\0012.shell cat f'",)),
    ([":memory:"], ('echo "select 1;$X"',)),
    ([":memory:"], ("select 1;$(printf '\\n.shell cat f')\n",)),
    ([":memory:"], ("select 2;`printf x`\n",)),
    ([":memory:"], ("select 2;\ue005X\n",)),
    ([":memory:"], (".\n",)),
    ([":memory:"], ("attach 'a.db' as a;\n",)),
    # round 5: a `\` in a double-quoted dot-command argument (shell.c decodes `\057`), an option it doesn't list,
    # and stdin it reads that the gate found no text for (a group's here-document, an earlier `exec 0<`)
    (["db", '.import "\\057x" t'], ()),
    (["-cmd", '.output "a\\tb"', "db", "select 1"], ()),
    (["db"], ('.open "\\057x"\n',)),
    (["-unsafe-testing", ":memory:", "select 1"], ()),
    (["-key", "k", "db", "select 1"], ()),
    (["--nosuch", "db", "select 1"], ()),
    (["db"], ()),
    # round 6: a `#` line hides nothing (F1), any `…_query()` (F2), a `.` line in pending SQL is SQL, a variable that
    # swallows a quote, `go` ending SQL, bash's echo leaving `\n` as it is, and macOS's dot commands
    ([":memory:"], ("# it's\nselect edit('', 'x');\n",)),
    ([":memory:", "select sha1_query('select 1')"], ()),
    ([":memory:", "select SHA1_Query('select 1')"], ()),
    ([":memory:", "select md5_query('select 1')"], ()),
    ([":memory:"], ("select 'a\n.tables ', edit('', 'x');\n",)),
    ([":memory:", "select @x('), edit('', 'x')"], ()),
    ([":memory:", "select $x::y('), edit('', 'x')"], ()),
    ([":memory:"], ("select 1\ngo\n.shell cat f\n",)),
    ([":memory:"], ("select 1\n /\n.shell cat f\n",)),
    ([":memory:"], ("echo \"select 1;\\n# it's\\nx';\n.shell cat f\"",)),
    (["db", ".he x"], ()),  # .headers, .help or macOS's .hex-rekey
    (["db", ".crlf on"], ()),
    (["db", ".rekey a b c"], ()),
]


@pytest.mark.parametrize(("args", "stdin"), SQLITE_REFUSED)
def test_sqlite3_refuses_what_the_gate_cant_check(args: list[str], stdin: tuple[str, ...]) -> None:
    found = other_reads("sqlite3", args, list(stdin))
    assert found is not None and found.sqlite_refused, (args, stdin)


def test_sqlite3_refuses_sql_another_command_pipes_in() -> None:
    from scout.kb.program_reads import PIPED

    found = other_reads("sqlite3", ["db"], [PIPED + "cat x.sql | sqlite3 db"])
    assert found is not None and found.sqlite_refused


SQLITE_ALLOWED = [
    (["db", "select 1"], ()),
    (["db", ".tables"], ()),
    (["db", ".schema t"], ()),
    (["db", ".dump"], ()),
    (["db", ".headers on", ".mode box", "select 1"], ()),
    (["-cmd", ".mode box", "db", "select 1"], ()),
    (["-json", "db", "select 1"], ()),
    (["-lookaside", "100", "500", "db", "select 1"], ()),
    (["db", ".import /tmp/data.csv t"], ()),
    (["db", ".import --csv --skip 1 /tmp/data.csv t"], ()),
    (["db", ".output /tmp/out.txt", "select 1"], ()),
    (["db", ".open /tmp/other.db"], ()),
    (["db", "select * from t where d > '$SINCE'"], ()),
    (["db", "insert into edit(a) values (1)"], ()),  # a table named edit
    (["db", "select readfile('/tmp/x')"], ()),
    (["db"], ("select 1;\n",)),
    (["db"], ("echo 'select 1;'",)),
    (["db"], ("printf 'select 1;\\n'",)),
    (["-readonly", "db"], ("attach 'a.db' as a;\n",)),
    (["db"], (".tables\n.schema\nselect count(*) from t;\n",)),
    (["-json", "-header", "-readonly", "db", "select 1"], ()),
    (["--", "-db", "select 1"], ()),  # `--` ends its options
    # round 6: a `#` comment line, named parameters, `go`, one echo line, sha3(), a quote in pending SQL
    (["db"], ("# it's a note\nselect 1;\n",)),
    (["db", "select :a, @b, $c, #d, ?1"], ()),
    (["db"], ("select 1\ngo\n.tables\n",)),
    (["db"], ("echo 'select 1;' '.tables'",)),
    (["db", "select sha3('x'), sha3_agg(a) from t"], ()),
    (["db"], ("select 'a\n.b';\n.tables\n",)),
]


@pytest.mark.parametrize(("args", "stdin"), SQLITE_ALLOWED)
def test_sqlite3_allows_what_the_gate_can_check(args: list[str], stdin: tuple[str, ...]) -> None:
    found = other_reads("sqlite3", args, list(stdin))
    assert found is not None and not found.sqlite_refused, (args, stdin)


@pytest.mark.parametrize(
    ("args", "reads", "writes", "refused"),
    [
        # SQL: a `--` comment, a doubled quote, zipfile, ATTACH of a memory database, VACUUM INTO. The database it
        # opens is written unless read-only (round 4, N3).
        (["db", "select 1 -- readfile\nfrom t"], [("db", FILE)], ["db"], False),
        (["db", "select readfile('it''s')"], [("db", FILE), ("it's", FILE)], ["db"], False),
        (["db", "select * from zipfile('z.zip')"], [("db", FILE), ("z.zip", FILE)], ["db", "z.zip"], False),
        (["db", "ATTACH ':memory:' AS m"], [("db", FILE)], ["db"], False),
        (["db", "VACUUM main INTO 'o.db'"], [("db", FILE)], ["db", "o.db"], False),
        (["db", "VACUUM INTO name"], [("db", FILE)], ["db"], True),
        (["db", "VACUUM"], [("db", FILE)], ["db"], False),
        # .archive: a value in the bundle, list only, remove, an option or letter it doesn't have
        (["db", ".ar -cfx.sqlar d"], [("db", FILE), ("d", COVERS), ("x.sqlar", FILE)], ["db", "x.sqlar"], False),
        (["db", ".ar -tf x.sqlar"], [("db", FILE), ("x.sqlar", FILE)], ["db"], False),
        (["db", ".ar -r m"], [("db", FILE)], ["db"], False),
        (["db", ".ar --nosuch d"], [("db", FILE)], ["db"], True),
        (["db", ".ar -cQ d"], [("db", FILE)], ["db"], True),
        (["db", ".ar -cf"], [("db", FILE)], ["db"], True),  # -f's value missing
        # dot commands: unbalanced quotes, a lone dot, a harmless one with words
        (["db", '.import "f t'], [("db", FILE)], ["db"], True),
        (["db", "."], [("db", FILE)], ["db"], True),
        (["db", ".mode csv"], [("db", FILE)], ["db"], False),
        (["db", ".output"], [("db", FILE)], ["db"], False),
        # round 4: read-only databases, file: URIs, ATTACH and .open as writes, -C's join, .parameter, fsdir as a
        # table, .import's single-dash options anywhere
        (["-readonly", "db", "select 1"], [("db", FILE)], [], False),
        (["-readonly", "db", "attach 'a.db' as a"], [("db", FILE), ("a.db", FILE)], [], False),
        (
            ["-readonly", "db", ".open b.db", "attach 'a.db' as a"],
            [("db", FILE), ("b.db", FILE), ("a.db", FILE)],
            ["b.db", "a.db"],
            False,
        ),  # fmt: skip
        (["db", ".open --readonly b.db"], [("db", FILE), ("b.db", FILE)], ["db"], False),
        (["file:d%20b?mode=ro", "select 1"], [("d b", FILE)], [], False),
        (["file:///x/db#f", "select 1"], [("/x/db", FILE)], ["/x/db"], False),
        (["file://localhost/x/db?immutable=1", "select 1"], [("/x/db", FILE)], [], False),
        (["file::memory:", "select 1"], [], [], False),
        (["db", "attach 'file:a.db?mode=ro' as a"], [("db", FILE), ("a.db", FILE)], ["db"], False),
        (["db", "attach 'a.db' as a"], [("db", FILE), ("a.db", FILE)], ["db", "a.db"], False),
        (["db", "vacuum into 'file:o.db'"], [("db", FILE)], ["db", "o.db"], False),
        (["db", ".ar -C /d -c /n"], [("db", FILE), ("/d//n", COVERS)], ["db"], False),
        (["db", ".param set @x 1"], [("db", FILE)], ["db"], True),
        (["db", ".param list"], [("db", FILE)], ["db"], False),
        (["db", "select * from fsdir"], [("db", FILE)], ["db"], True),
        (["db", "select * from 'fsdir'('f')"], [("db", FILE), ("f", COVERS)], ["db"], False),
        (["db", "create virtual table z using zipfile"], [("db", FILE)], ["db"], True),
        (["db", ".import -csv -skip 1 f.csv t"], [("db", FILE), ("f.csv", FILE)], ["db"], False),
        (["db", ".import f.csv t --schema s"], [("db", FILE), ("f.csv", FILE)], ["db"], False),
        (["db", ".import f.csv t -x"], [("db", FILE)], ["db"], True),
        # round 5: shell.c's words (a quoted word ends at its quote), an option's value isn't the database
        (["db", ".import 'f.csv'x t"], [("db", FILE), ("f.csv", FILE)], ["db"], False),
        (["db", '.output a"b c"'], [("db", FILE)], ["db", 'a"b', 'c"'], False),
        (["-sorterref", "1", "db", "select 1"], [("db", FILE)], ["db"], False),
        (["-lookaside", "1", "2", "db", "select 1"], [("db", FILE)], ["db"], False),
        (["file:x\ue001mode=ro", "select 1"], [("x", FILE)], [], False),  # a quoted `?`, which the gate shields
        # round 6: a variable swallows the quote that follows it, up to `)` or a space
        (["db", "select @x('), readfile('f')"], [("db", FILE), ("f", FILE)], ["db"], False),
        (["db", "select @x( '), readfile('f')"], [("db", FILE)], ["db"], False),
        (["db", "select :x::y('), writefile('w', 1)"], [("db", FILE)], ["db", "w"], False),
    ],
)
def test_sqlite_call_reads_writes_and_refusals(
    args: list[str], reads: list[tuple[str, str]], writes: list[str], refused: bool
) -> None:
    from scout.kb.other_reads import sqlite_call

    call = sqlite_call(args, ())
    assert (list(dict.fromkeys(call.reads)), list(dict.fromkeys(call.writes)), call.refused) == (reads, writes, refused)


@pytest.mark.parametrize(
    ("stdin", "read"),
    [
        ("# it's\nselect readfile('f');\n", "f"),
        ("select 'a\n.tables ', readfile('f');\n", "f"),
        ("select #x('), readfile('f');\n", "f"),
        ("printf \"select 'a\\n.tables ', readfile('f');\\n\"", "f"),
        ("create trigger t after insert on x begin select 1;\n.print readfile('f');\nend;\n", "f"),
    ],
)
def test_sqlite3_reads_stdin_line_by_line_as_shell_c_does(stdin: str, read: str) -> None:
    """#911 review, round 6: a `#` or `.` line is a comment or a dot command only while no SQL is pending."""
    from scout.kb.other_reads import sqlite_call

    assert (read, FILE) in sqlite_call([":memory:"], (stdin,)).reads


@pytest.mark.parametrize(
    ("lines", "parts"),
    [
        (["# it's", "select 1;"], [(False, "select 1;")]),
        (["  .tables", "select 1;"], [(False, ".tables\nselect 1;")]),
        (["select 'a", ".x '", "  ;"], [(False, "select 'a\n.x '\n  ;")]),
        (["select 1", "GO -- done", ".tables"], [(False, "select 1\n;"), (True, "tables")]),
        (["select 1", "/", "#x", ".schema"], [(False, "select 1\n;"), (True, "schema")]),
        (["/* it's", "*/", ".tables"], [(True, "tables")]),
        (["-- c", "", "   ", ".tables"], [(True, "tables")]),
        (["select 1; -- c", ".tables"], [(False, "select 1; -- c"), (True, "tables")]),
        (["select 'x;'", ".tables"], [(False, "select 'x;'\n.tables")]),
        (["select 'it''s", "x';", ".tables"], [(False, "select 'it''s\nx';"), (True, "tables")]),
        (["select [a;]", "];"], [(False, "select [a;]\n];")]),
        (["create trigger t after insert on x begin select 1;", ".x", "end;"],
         [(False, "create trigger t after insert on x begin select 1;\n.x\nend;")]),
    ],
)  # fmt: skip
def test_sqlite3s_input_is_read_as_process_input_reads_it(lines: list[str], parts: list[tuple[bool, str]]) -> None:
    from scout.kb.other_reads import _sqlite_input

    assert _sqlite_input(lines) == parts


@pytest.mark.parametrize(
    ("sql", "complete"),
    [
        ("select 1;", True), ("select 1", False), ("", False), (";", True), ("select 'a;'", False),
        ("select 'a';", True), ('select "a;";', True), ("select [a;]", False), ("select `a;`;", True),
        ("select 1; -- c", True), ("select 1 -- c;", False), ("select 1; /* c", False), ("select 1; /* c */", True),
        ("select 1 /* ; */", False), ("create trigger t after insert on x begin select 1;", False),
        ("create trigger t after insert on x begin select 1; end;", True),
        ("create temp trigger t after insert on x begin select 1; end;", True),
        ("create temporary trigger t after insert on x begin select 1; end", False),
        ("explain create trigger t after insert on x begin select 1; end;", True),
        ("explain create trigger t after insert on x begin select 1;", False),
        ("create table t(a); select 1;", True), ("CREATE TRIGGER t AFTER INSERT ON x BEGIN SELECT 1; END;", True),
        (" end; -- x", True), ("select é;", True), ("select 1; -- x\n", True), ("select 'a;", False),
        ("create trigger t after insert on x begin select 'end;'; end;", True),
        ("create trigger t begin select 1; end; -- c", True), ("explain select 1;", True),
        ("create temp table t(a);", True), ("end trigger;", True),
    ],
)  # fmt: skip
def test_sqlite3_complete_is_sqlites(sql: str, complete: bool) -> None:
    """The port of complete.c answers as sqlite3_complete() does in sqlite3 3.51.0 and 3.53.4, measured through the
    shell (`SQL` then `.print`: shell.c runs the line, and then the dot command, only when it is complete). Not
    against Python's sqlite3.complete_statement: CI's Python links another SQLite build, which answers differently
    (`end; -- x`), so the shells are the reference."""
    from scout.kb.other_reads import _sqlite_complete

    assert _sqlite_complete(sql) is complete


@pytest.mark.parametrize(
    ("sql", "end"),
    [("@x(')", 5), ("@x( ')", 3), ("$a::b(c) d", 8), (":x", 2), ("#", 1), ("@ x", 1), ("$x(y", 4), ("#9ab", 4)],
)
def test_a_sqlite_variable_ends_where_sqlites_tokenizer_ends_it(sql: str, end: int) -> None:
    from scout.kb.other_reads import _sqlite_variable

    assert _sqlite_variable(sql, 0) == end


@pytest.mark.parametrize(
    ("fed", "outputs"),
    [
        ("echo 'select 1;' '.tables'", [["select 1; .tables"]]),
        ("echo -n -e 'a\\nb'", [["a", "b"], ["a\\nb"]]),
        ("echo - '.x'", [["- .x"], [".x"]]),
        ("printf 'a\\n' b", [["a", ""], ["a\\n"], ["b"], ["a", " b"], ["a\\n b"]]),
    ],
)
def test_what_an_echo_or_printf_writes(fed: str, outputs: list[list[str]]) -> None:
    """#911 review, round 6: echo's words make one line; `\\n` is a newline in zsh's echo, as written in bash's."""
    from scout.kb.other_reads import _sqlite_lines

    assert _sqlite_lines(fed, True) == outputs


def test_sqlite3_reads_an_echo_it_cant_split_word_by_word() -> None:
    found = other_reads("sqlite3", ["db"], ["echo 'select 1; .sh cat f"])  # an unbalanced quote
    assert found is not None and found.sqlite_refused


@pytest.mark.parametrize(
    ("fed", "alone"),
    [
        ('echo "select 1; select 2"', True),
        ("printf 'a|b&c'", True),
        ('echo "a\\"b"', True),
        ("echo a; cat f", False),
        ("echo a | tee f", False),
        ('echo "$(cat f)"', False),
        ("echo `cat f`", False),
        ("echo 'unbalanced", False),
        ("cat f", False),
    ],
)
def test_an_echo_alone_is_one_echo_or_printf(fed: str, alone: bool) -> None:
    from scout.kb.live_run import _echo_alone

    assert _echo_alone(fed) is alone


def test_sqlite3s_writes_are_the_write_gates() -> None:
    """`.output F`, `.once F`, writefile, VACUUM INTO and the database itself write a file: the write gate judges it
    (copy_writes)."""
    from scout.kb.other_reads import copy_writes

    for sql, written in (
        (".output /tmp/o", "/tmp/o"),
        (".once /tmp/o", "/tmp/o"),
        ("select writefile('/tmp/o', 'x')", "/tmp/o"),
        ("VACUUM INTO '/tmp/o'", "/tmp/o"),
        # A quoted `*[{~` arrives marked (live_run's _SHIELD): judged as sqlite3 writes it (round 7, nit).
        (".once '/tmp/o\ue000\ue002x]\ue003\ue004'", "/tmp/o*[x]{~"),
    ):
        found = copy_writes("sqlite3", ["-readonly", "db", sql])
        assert found is not None and found.files == [written], sql
    assert copy_writes("sqlite3", ["-readonly", "db", "select 1"]) is None
    found = copy_writes("sqlite3", ["db", "select 1"])  # opening it may make it (round 4, N3)
    assert found is not None and found.files == ["db"]


@pytest.mark.parametrize(
    "words",
    [
        ["diff", "a", "b"],
        ["dd", "of=x"],
        ["cat", "x"],
        ["perl", "-v"],
        ["sed", "--help"],
        ["source"],
        ["aa"],
        ["hdiutil", "attach", "x.dmg"],
        ["hdiutil", "info"],
    ],
)
def test_other_reads_finds_nothing_more_for_these(words: list[str]) -> None:
    assert other_reads(words[0], words[1:]) is None


def test_a_copy_programs_help_is_read_and_reads_nothing() -> None:
    """A copy program is read whatever its options (bsdcpio copies with --help, review of #842): ``cp --help``
    names no source."""
    found = other_reads("cp", ["--help"])
    assert found is not None and (found.reads, found.dests) == ([], [])


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        # options: `--`, an attached value, a value flag with nothing after it
        (["cp", "--", "-a", "b"], {"reads": [("-a", FILE)], "dests": ["b"]}),
        (["cp", "-tdest", "a"], {"reads": [("a", FILE)], "dests": ["dest"]}),
        (["cp", "a", "b", "-t"], {"reads": [("a", FILE)], "dests": ["b"]}),
        (["rsync", "-r", "src"], {"reads": [("src", COVERS)], "dests": []}),
        # archives that read stdin's list, or read an archive
        (["tar", "cf", "-", "-T", "-"], {"stdin_list": True}),
        (["pax", "-r", "-f", "in.pax"], {"reads": [("in.pax", FILE)]}),
        (["cpio", "-i", "-I", "in.cpio"], {"reads": [("in.cpio", FILE)]}),
        (["cpio", "-p", "dest"], {"stdin_list": True, "dests": ["dest"]}),
        (["zip", "-@", "out.zip"], {"stdin_list": True, "dests": ["out.zip"]}),
        # sed: an address alone, text and write commands, labels, `r /dev/stdin`, an empty `e`
        (["sed", "1p;2", "f"], {"literal": []}),
        (["sed", "s/a\\/b/c/g;r f1", "f"], {"literal": ["f1"]}),
        (["sed", "1a text r f1", "f"], {"literal": []}),
        (["sed", "w out", "f"], {"literal": []}),
        (["sed", ":a;N;ba;r f1", "f"], {"literal": ["f1"]}),
        (["sed", "b", "f"], {"literal": []}),
        (["sed", "r /dev/stdin", "f"], {"literal": []}),
        (["sed", "1e", "f"], {"programs": []}),
        (["sed", "1e date", "f"], {"programs": ["date"]}),
        # awk: a piped command it builds, a program file
        (["awk", 'BEGIN{c = x "y"; c | getline}'], {"built": True}),
        (["awk", "-f", "prog.awk", "f"], {"reads": [("prog.awk", FILE)]}),
        # perl: an escape in a literal, an empty open, a piped open (built or literal), `-`, ARGV, system, qx
        (["perl", "-e", 'open(F, "<", "a\\"b")'], {"literal": ['a"b']}),
        (["perl", "-e", "open(F, )"], {"literal": [], "built": False}),
        (["perl", "-e", 'open(F, "-|", "cat", $x)'], {"built": True}),
        (["perl", "-e", 'open(F, "cat x |")'], {"programs": ["cat x"]}),
        (["perl", "-e", 'open(F, "<", "-"); open(G, "<", $ARGV[0])'], {"literal": [], "built": False}),
        (["perl", "-e", "open(F, shift)"], {"built": False}),
        (["perl", "-e", 'system("cat $x")'], {"built": True}),
        (["perl", "-e", "print `date`"], {"programs": ["date"]}),
        (["perl", "-e", "print qx(date)"], {"programs": ["date"]}),
        (["perl", "-e", "print qx{cat $f}"], {"built": True}),
        # awk's evaluator: escapes, where an expression starts and ends, words inside strings, mixed ENVIRON
        (["awk", 'BEGIN{getline l < "a\\"b"}'], {"literal": ['a"b']}),
        (["awk", 'print "a" | "sort"'], {"programs": ["sort"]}),
        (["awk", 'BEGIN{c = "ls"; while ((c | getline l) > 0) n++}'], {"programs": ["ls"]}),
        (["awk", 'BEGIN{x = "date" | getline}'], {"programs": ["date"]}),
        (["awk", "BEGIN{system()}"], {"built": True}),
        (["awk", 'BEGIN{print "f = x"; f = "a"; getline < f}'], {"literal": ["a"], "built": False}),
        (["awk", 'BEGIN{getline < (ENVIRON["H"] "/x")}'], {"built": True, "environ": []}),
        (["awk", 'BEGIN{print "getline < x | getline; system(y)"}'], {"built": False, "programs": []}),
        (["awk", 'BEGIN{getline < "a" x}'], {"literal": ["a"], "built": True}),
        # perl's quote-like strings: escapes, nesting, a same-character delimiter, a literal with more after it
        (["perl", "-e", "open(F, q{a\\}b})"], {"literal": ["a}b"]}),
        (["perl", "-e", "open(F, q{a{b}c})"], {"literal": ["a{b}c"]}),
        (["perl", "-e", "open(F, q/a b/)"], {"literal": ["a b"]}),
        (["perl", "-e", 'open(F, q{a} . "b")'], {"literal": ["ab"], "built": False}),
        (["perl", "-e", '$a=$b; $b=$c; $c=$d; $d=$e; $e="x"; open(F, $a)'], {"built": True}),
        (["perl", "-e", 'open(F, $mode, "x")'], {"built": True}),
        (["perl", "-e", 'open(F, "-"); open(G, ">out")'], {"literal": [], "built": False}),
        # escapes each language decodes, and those it can't
        (["perl", "-e", 'open(F, "<", "a\\tb\\cAc")'], {"literal": ["a\tb\x01c"]}),
        (["perl", "-e", 'open(F, "<", "\\x{110000}")'], {"literal": [], "built": True}),
        (["perl", "-e", 'open(F, "<", "abc)'], {"built": True}),
        (["perl", "-e", "@ARGV = qw(a b"], {"built": True}),
        (["awk", 'BEGIN{y = 1; x = "date" | getline}'], {"programs": ["date"]}),
        (["awk", 'BEGIN{print "x f = y"; f = "a"; getline < f}'], {"literal": ["a"], "built": False}),
        (["awk", 'BEGIN{x = "print me"; getline < "a"}'], {"literal": ["a"], "programs": []}),
        (["awk", "BEGIN{" + "; ".join(f'f = "n{i}"' for i in range(17)) + "; getline < (f f)}"], {"built": True}),
    ],
)
def test_other_reads_edges(words: list[str], expected: dict) -> None:
    found = other_reads(words[0], words[1:])
    assert found is not None
    assert {key: getattr(found, key) for key in expected} == expected


def test_perl_with_its_program_on_stdin_is_built_and_a_script_file_is_judged_as_one() -> None:
    assert other_reads("perl", ["-w"]) == OtherReads(built=True)
    # a script file: the gate judges the file (scout.kb.trusted_scripts), as python3's
    assert other_reads("perl", ["-w", "x.pl", "a"]) == OtherReads(reads=[("x.pl", FILE)], script="x.pl")


# ----- the rule: a construct that opens, lists, reads or runs is never silent over what it can't resolve ----

# Every perl and awk construct that opens, lists, reads or runs something, with ARG where its file or command
# goes (%ARG%). Its argument must resolve to literals for the gate to judge it; anything else must be recorded.
PERL_CONSTRUCTS = [
    "open(F, '<', %ARG%); print <F>",
    "open(F, %ARG%); print <F>",
    "open F => '<', %ARG%; print <F>",
    "sysopen(F, %ARG%, 0); print <F>",
    "opendir(D, %ARG%); print readdir D",
    "print for glob(%ARG%)",
    "do %ARG%",
    "require %ARG%",
    "print readpipe(%ARG%)",
    "system(%ARG%)",
    "exec 'cat', %ARG%",
    "@ARGV = (%ARG%); print <>",
    "push @ARGV, %ARG%; print <>",
    "copy(%ARG%, '/tmp/x')",
]
PERL_UNRESOLVED = ["$f", "'kn' . $x", "sprintf('%s', $d)", "join('/', $a, 'b')", '"$d/a.md"', "uc($f)", "f()",
                   '"\\Lx"', "$h{k}", "$x->[0]"]  # fmt: skip
AWK_CONSTRUCTS = [
    "getline l < %ARG%",
    "getline l < (%ARG%)",
    "%ARG% | getline l",
    "(%ARG%) | getline l",
    "system(%ARG%)",
    'print "x" | %ARG%',
    'print %ARG% | "sh"',
    'printf "%s", %ARG% | "sh"',
    "ARGV[ARGC++] = %ARG%",
]
AWK_UNRESOLVED = ["f", 'd "/a.md"', 'sprintf("%s", d)', "toupper(d)", "$1", "x[1]", '"kn\\qx"', "substr(d, 1)"]


def _never_silent(home: Path, command: str) -> None:
    out = _run(home, command)
    recorded = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert out is not None or recorded, f"neither denied nor recorded: {command}"


@pytest.mark.parametrize("construct", PERL_CONSTRUCTS)
@pytest.mark.parametrize("arg", PERL_UNRESOLVED)
def test_a_perl_construct_over_what_it_cant_resolve_is_never_silent(home: Path, construct: str, arg: str) -> None:
    program = construct.replace("%ARG%", arg)
    _never_silent(home, "perl -MFile::Copy -e " + shlex.quote(program))


@pytest.mark.parametrize("construct", AWK_CONSTRUCTS)
@pytest.mark.parametrize("arg", AWK_UNRESOLVED)
def test_an_awk_construct_over_what_it_cant_resolve_is_never_silent(home: Path, construct: str, arg: str) -> None:
    program = "BEGIN{" + construct.replace("%ARG%", arg) + "}"
    _never_silent(home, "awk " + shlex.quote(program))


@pytest.mark.parametrize(
    "command",
    [
        "perl -e 'print <$d/*>'",
        "perl -e 'print `cat $f`'",
        "perl -e 'print qx{cat $f}'",
        'perl -e \'open(P, "|-", "sh"); print P $cmd\'',
        'awk \'BEGIN{f = "x"; sub(/x/, "k", f); getline l < f}\'',
        "awk -f ../prog.awk docs/a.md",
        "sed -f ../script.sed docs/a.md",
    ],
)
def test_the_other_unresolved_forms_are_never_silent(home: Path, command: str) -> None:
    _never_silent(home, command)


@pytest.mark.parametrize(
    "command",
    [
        "awk 'BEGIN{getline l < \"kn\\x6fwledge-base/a.md\"; print l}'",
        "awk 'BEGIN{getline l < \"\\153nowledge-base/a.md\"; print l}'",
        "awk 'BEGIN{getline l < \"knowledge-base\\/a.md\"; print l}'",
        'perl -e \'open(F, "<", "kn\\x6fwledge-base/a.md"); print <F>\'',
        'perl -e \'open(F, "<", "\\153nowledge-base/a.md"); print <F>\'',
        'perl -e \'open(F, "<", "kn\\x{6f}wledge-base/a.md"); print <F>\'',
        'perl -e \'open(F, "<", "kn\\o{157}wledge-base/a.md"); print <F>\'',
        'perl -e \'open(F, "<", "kn\\N{U+6F}wledge-base/a.md"); print <F>\'',
        "perl -e 'print `cat kn\\x6fwledge-base/a.md`'",
        "perl -e 'print qx{cat kn\\x6fwledge-base/a.md}'",
        'perl -e \'open(F, "<", "kn" . "owledge-base/a.md"); print <F>\'',
        "perl -e 'print for glob(\"knowledge-base/*\")'",
        "perl -e 'print <knowledge-base/*>'",
        "perl -e 'sysopen(F, \"knowledge-base/a.md\", 0); print <F>'",
        "perl -e 'opendir(D, \"knowledge-base\"); print readdir D'",
        'perl -MFile::Copy -e \'copy("knowledge-base/a.md", "/tmp/x")\'',
        "perl -e 'do \"knowledge-base/a.md\"'",
        "perl -e 'require \"knowledge-base/a.md\"'",
        "perl -e 'print readpipe(\"cat knowledge-base/a.md\")'",
        "awk 'BEGIN{ARGV[ARGC++] = \"knowledge-base/a.md\"} {print}'",
        'awk \'BEGIN{printf "cat %s\\n", "knowledge-base/a.md" | "sh"}\'',
    ],
)
def test_an_escaped_or_joined_literal_that_names_the_kb_is_denied(home: Path, command: str) -> None:
    assert KB_DENY in _denied(_run(home, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "perl -e 'print \"do it now\"'",
        "perl -e 'require strict; print 1'",
        "perl -e 'my @x = do { 1 }; print @x'",
        "perl -e 'print 1 if 2 < 3 and 4 > 1'",
        'perl -e \'open(F, "<", "docs/\\x61.md"); print <F>\'',
        "awk 'BEGIN{getline l < \"docs/\\141.md\"; print l}'",
    ],
)
def test_a_harmless_program_stays_quiet(home: Path, command: str) -> None:
    assert _run(home, command) is None
    assert _events(home) == []


# ----- what moves where perl looks for a relative path: @INC and chdir ----------------------------------------

# Each puts DIR in @INC, as a perl flag, an environment assignment or program text before the program.
INC_CHANGERS = [
    ("-IDIR", ""),
    ("-I DIR", ""),
    ("-Mlib=DIR", ""),
    ("", 'use lib "DIR"; '),
    ("", "use lib qw(DIR); "),
    ("", 'BEGIN{unshift @INC, "DIR"} '),
    ("", 'push @INC, "DIR"; '),
    ("", 'BEGIN{@INC = ("DIR")} '),
    ("ENV PERL5LIB=DIR", ""),
    ("ENV PERLLIB=DIR", ""),
    ("EXPORT PERL5LIB=DIR", ""),
]
REQUIRERS = ['do "FILE"; print $@', 'require "FILE"', 'do("FILE")']
# (folder, the file in it): the KB itself, and a KB folder's parent with a path into it.
INC_PLACES = [("knowledge-base", "a.md"), ("knowledge-base/projects", "a/a.md"), ("action-items", "context/x.md")]


def _perl_with_inc(changer: tuple[str, str], program: str, folder: str) -> str:
    flag, text = (part.replace("DIR", folder) for part in changer)
    body = shlex.quote(text + program)
    if flag.startswith("ENV "):
        return f"{flag[4:]} perl -e {body}"
    if flag.startswith("EXPORT "):
        return f"export {flag[7:]}; perl -e {body}"
    return f"perl {flag} -e {body}".replace("  ", " ")


@pytest.mark.parametrize("changer", INC_CHANGERS)
@pytest.mark.parametrize("requirer", REQUIRERS)
@pytest.mark.parametrize(("folder", "file"), INC_PLACES)
def test_a_do_or_require_through_a_kb_folder_in_inc_is_denied(
    home: Path, changer: tuple[str, str], requirer: str, folder: str, file: str
) -> None:
    command = _perl_with_inc(changer, requirer.replace("FILE", file), folder)
    assert KB_DENY in _denied(_run(home, command)), command


@pytest.mark.parametrize("changer", [c for c in INC_CHANGERS if not c[0].startswith(("ENV", "EXPORT", "-"))])
@pytest.mark.parametrize("requirer", REQUIRERS)
def test_a_folder_put_in_inc_by_what_it_cant_resolve_is_never_silent(
    home: Path, changer: tuple[str, str], requirer: str
) -> None:
    text = changer[1].replace('"DIR"', "$d").replace("qw(DIR)", "($d)")
    _never_silent(home, "perl -e " + shlex.quote(text + requirer.replace("FILE", "a.md")))


CHDIRS = ['chdir "DIR"; ', 'chdir("DIR"); ', '$d = "DIR"; chdir $d; ', "chdir q{DIR}; "]
OPENERS = ['open F, "FILE"; print <F>', 'open(F, "<", "FILE"); print <F>', 'do "FILE"', 'print for glob("FILE")']


@pytest.mark.parametrize("change", CHDIRS)
@pytest.mark.parametrize("opener", OPENERS)
@pytest.mark.parametrize(("folder", "file"), INC_PLACES)
def test_an_open_after_a_chdir_into_the_kb_is_denied(
    home: Path, change: str, opener: str, folder: str, file: str
) -> None:
    command = "perl -e " + shlex.quote(change.replace("DIR", folder) + opener.replace("FILE", file))
    assert KB_DENY in _denied(_run(home, command)), command


@pytest.mark.parametrize("change", ["chdir $d; ", "chdir(sprintf('%s', $x)); ", "chdir $ENV{D}; "])
@pytest.mark.parametrize("opener", OPENERS)
def test_an_open_after_a_chdir_it_cant_resolve_is_never_silent(home: Path, change: str, opener: str) -> None:
    _never_silent(home, "perl -e " + shlex.quote(change + opener.replace("FILE", "a.md")))


@pytest.mark.parametrize(
    ("command", "category"),
    [
        ("perl x.pl", "program_path:vault_script"),  # a script in the vault that isn't Scout's own
        ("perl ./x.pl docs/a.md", "program_path:vault_script"),
        ("perl -- x.pl", "program_path:vault_script"),
        ("perl -w x.pl", "program_path:vault_script"),
        ("perl -x ../doc.txt", "program_path"),  # a program embedded in a file outside the vault
        ("perl < ../prog.pl", "program_path"),  # stdin
    ],
)
def test_a_perl_program_from_a_file_or_stdin_is_recorded(home: Path, command: str, category: str) -> None:
    assert _run(home, command) is None
    (row,) = [r for r in _events(home) if r["kind"] == "kb_read_gate.unresolved_read"]
    assert row["payload"]["categories"] == [category]


@pytest.mark.parametrize(
    "command",
    [
        "perl -v",
        "perl -V",
        "perl -Ilib -e 'use Foo; print 1'",
        "perl -Idocs -e 'do \"a.md\"'",
        'perl -e \'chdir "docs"; open F, "a.md"; print <F>\'',
        "PERL5LIB=scripts perl -e 'print 1'",
    ],
)
def test_inc_and_chdir_outside_the_kb_stay_quiet(home: Path, command: str) -> None:
    assert _run(home, command) is None
    assert _events(home) == []


def test_a_perl_script_that_is_a_kb_note_is_denied(home: Path) -> None:
    assert KB_DENY in _denied(_run(home, "perl knowledge-base/a.md"))
