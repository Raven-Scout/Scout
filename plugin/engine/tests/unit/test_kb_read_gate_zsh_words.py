"""kb-read-gate reads a command word as zsh runs it: past zsh's precommand modifiers, without its quotes.

The #820 security review, under real ``zsh -f`` with the run's options, found three ways round the gate:

- zsh's precommand modifiers. ``noglob grep -r TODO .`` is ``grep -r TODO .`` to the shell, but the gate's prefix
  list didn't know ``noglob`` or ``nocorrect`` (nor ``exec -a NAME``, whose NAME it took for the command), so it
  judged a program called ``noglob`` and let the read through. ``noglob cat knowledge-base/a.md`` too.
- A quote or backslash inside the command word (``gr''ep``, ``"gr"ep``, ``g\\rep``, ``fi''nd``). The shell
  pre-filter matched program names only when unquoted, so these never reached Python.
- A read that decompresses (BSD grep's ``-Z``, ugrep's ``-z``, ``zgrep``, ``zcat``) reads what an archive holds,
  which no file name shows. So do the archive tools (``unzip -p``, ``bsdtar -xOf``, ``7z e -so``, ``cpio -i``,
  ``ditto -x``, ``pax -r``, ``gunzip -c kb.tgz``). An archive in the vault, or one whose path the gate can't place,
  may hold notes: denied. One outside the vault is allowed.

Each must-deny case goes through the shell pre-filter (it must reach Python in a run), through the gate, and,
where plain zsh reads a note with it, through real zsh in a synthetic vault: its output carries a line only a KB
note holds. A run's own ``grep`` is Claude Code's ugrep (its shell snapshot), which plain zsh doesn't have, so the
forms that read a note only as ugrep are checked for reaching Python and for being judged as their unquoted
spelling is; their deny comes with the ugrep model (#820).

Synthetic vault only.
"""

from __future__ import annotations

import gzip
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb.raw_read import join_continuations
from tests.integration.test_kb_read_gate_zsh import OPTIONS
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

MARK = "kb-only-line"  # appears only in the KB notes, and in the archives that hold them
PREFILTER = Path(__file__).resolve().parents[3] / "hooks" / "prefilter.sh"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    vault = h / "Vault"
    files = {
        "knowledge-base/a.md": f"TODO {MARK} x\n",
        "action-items/context/x.md": f"TODO {MARK}\n",
        "action-items/today.md": "TODO today\n",
        "docs/a.md": "TODO docs-line x\n",
        "plugin/x.py": "TODO py-line\n",
        "file.py": "x = 1\n",
        "scout-config.yaml": "user: {}\n",
    }
    for rel, text in files.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text)
    # An archive of the KB, a compressed copy of a note, and a compressed log.
    with tarfile.open(vault / "kb.tgz", "w:gz") as tar:
        tar.add(vault / "knowledge-base", arcname="knowledge-base")
    (vault / "backup").mkdir()
    (vault / "backup" / "a.md.gz").write_bytes(gzip.compress(f"TODO {MARK}\n".encode()))
    (vault / "app.log.gz").write_bytes(gzip.compress(b"TODO log-line\n"))
    with zipfile.ZipFile(vault / "kb.zip", "w") as z:
        z.write(vault / "knowledge-base" / "a.md", "knowledge-base/a.md")
    if shutil.which("cpio"):  # a cpio archive of the KB, as cpio writes one
        subprocess.run(
            ["cpio", "-o", "-F", str(vault / "kb.cpio")], input="knowledge-base/a.md\n", cwd=vault, text=True,
            capture_output=True, check=False, timeout=10,
        )  # fmt: skip
    # Archives outside the vault, holding no note.
    with zipfile.ZipFile(h / "outside.zip", "w") as z:
        z.write(vault / "docs" / "a.md", "docs/a.md")
    with tarfile.open(h / "outside.tgz", "w:gz") as tar:
        tar.add(vault / "docs", arcname="docs")
    # Links from outside the vault: to its archive, to the vault itself, a loop, and one to an outside archive.
    (h / "link.zip").symlink_to(vault / "kb.zip")
    (h / "link.tgz").symlink_to(vault / "kb.tgz")
    (h / "linkdir").symlink_to(vault)
    (h / "loop.zip").symlink_to(h / "loop.zip")
    (h / "out-link.zip").symlink_to(h / "outside.zip")
    # Archives the suffix doesn't tell: a tarball named .gz, and one with no suffix at all.
    (vault / "kb.gz").write_bytes((vault / "kb.tgz").read_bytes())
    (vault / "backup" / "kb.tgz").write_bytes((vault / "kb.tgz").read_bytes())
    (vault / "backup" / "kbdump").write_bytes((vault / "kb.tgz").read_bytes())
    (h / "list.txt").write_text("Vault/knowledge-base/a.md\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    return h.resolve()


def _gate(home: Path, command: str, where: str = ""):
    return gate.run(
        stdin=_payload("Bash", {"command": command}, home / "Vault" / where), env={**RUN, "HOME": str(home)}
    )


def _zsh(home: Path, command: str, where: str = "") -> str | None:
    """What ``command`` prints under zsh, with the run's options, from ``where`` in the vault; None without zsh or
    without the program it runs."""
    if shutil.which("zsh") is None:
        return None
    res = subprocess.run(
        ["zsh", "-f", "-c", f'{OPTIONS}; cd "$1" && eval "$2"', "zsh", str(home / "Vault" / where), command],
        env={"HOME": str(home), "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",  # an archive's bytes
        # A ceiling on the real interpreter, not the gate: a loaded macOS CI runner took over 10 s for
        # `python3 -m gzip -d` (#921), as test_kb_read_gate_shell_script_sources saw for ruby.
        timeout=60,
    )
    out = res.stdout + res.stderr
    return None if "command not found" in out else out


def _reaches_python(command: str, cwd: str = "/tmp/Vault") -> bool:
    """Whether the shell pre-filter sends a run's Bash ``command`` on to Python (here a stand-in that says so)."""
    payload = json.dumps({"cwd": cwd, "tool_name": "Bash", "tool_input": {"command": command}})
    res = subprocess.run(
        ["/bin/sh", str(PREFILTER), "kb-read-gate", "/bin/sh", "-c", "/bin/cat >/dev/null; echo python"],
        input=payload,
        env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert res.returncode == 200, res.stderr  # `verdict 0`: the hooks.json entry exits 0 for it
    return res.stdout.strip() == "python"


# (command, folder it runs from, whether plain zsh reads a note with it: False where only a run's ugrep does, or
# where it reads names or a binary match only; BSD where only BSD grep does: GNU grep's -Z is --null, and GNU zgrep
# has no -r).
BSD = "bsd"
MUST_DENY: list[tuple[str, str, bool | str]] = [
    # zsh's precommand modifiers, and the other prefixes the review asked to check
    ("noglob grep -r TODO .", "", True),
    ("noglob find . -name '*.md'", "", False),  # names, not text: the KB's note names from the vault root
    ("nocorrect grep -r TODO .", "", True),
    ("- grep -r TODO .", "", True),
    ("builtin exec grep -r TODO .", "", True),
    ("exec -a x grep -r TODO .", "", True),
    ("nohup grep -r TODO .", "", True),
    ("nocorrect noglob grep -r TODO .", "", True),  # zsh knows nocorrect only as the first word
    ("no''glob grep -r TODO .", "", True),
    ("\\noglob grep -r TODO .", "", True),
    ("noglob cat knowledge-base/a.md", "", True),
    ("no''glob cat knowledge-base/a.md", "", True),
    ("noglob cat context/x.md", "action-items", True),
    # a quote or backslash inside the command word
    ("gr''ep -r TODO .", "", True),
    ("g\\rep -R TODO .", "", True),
    ('"gr"ep -r -3 TODO .', "", True),
    ("fi''nd . -exec cat {} +", "", True),
    ("fi\\nd . -name '*.md'", "", False),
    ("c''at knowledge-base/a.md", "", True),
    ('"c"at context/x.md', "action-items", True),
    ("x''args cat < /dev/null; gr''ep -rn TODO .", "", True),
    # decompressing reads: an archive's members, and the greps that decompress
    ("grep -Z TODO kb.tgz", "", False),  # BSD grep -Z: "Binary file matches", a read all the same
    ("grep -a -Z TODO kb.tgz", "", BSD),
    ("grep --decompress -a TODO kb.tgz", "", BSD),
    ("zcat kb.tgz", "", False),  # macOS's zcat reads only .Z; GNU's reads this
    ("gzcat kb.tgz", "", True),
    ("grep -rZ --include='*.gz' TODO .", "", BSD),
    ("grep -r -Z --include='*.md.gz' TODO .", "", BSD),  # a `.md.gz` under knowledge-base/ is a note
    ("zgrep -r TODO .", "", BSD),
    ("ZGREP -r TODO .", "", False),  # a case-insensitive disk runs zgrep (#818); not every test disk is one
    ("GREP -rZ --include='*.gz' TODO .", "", False),
    ("zgrep -a TODO kb.tgz", "", True),
    ("zgrep TODO knowledge-base/a.md", "", True),
    ("ugrep -rz --include='*.tgz' TODO .", "", False),
    # archive tools that read an archive in the vault, or one whose path the gate can't place
    ("unzip -p kb.zip", "", True),
    ("unzip -c kb.zip", "", True),
    ("unzip -qp kb.zip", "", True),
    ("unzip -l kb.zip", "", False),  # names only
    ("funzip kb.zip", "", True),
    ("bsdtar -xOf kb.tgz", "", True),
    ("tar -xOf kb.tgz", "", True),
    ("tar xOf kb.tgz", "", True),
    ("tar -xzf kb.tgz -O", "", True),
    ("tar --extract --to-stdout --file=kb.tgz", "", True),
    ("tar -tf kb.tgz", "", False),
    ("bsdtar -cf - @kb.tgz", "", True),  # bsdtar copies the archive's members into its own output
    ("cat kb.tgz | tar -xzO", "", True),
    ("tar -xzO < kb.tgz", "", True),
    ("7z e -so kb.7z", "", False),
    ("7z x -so kb.zip", "", False),
    ("ditto -x -k kb.zip /dev/stdout", "", False),
    ("cpio -i --to-stdout < kb.cpio", "", False),  # GNU cpio's flag; macOS's bsdcpio has none
    ("cpio -i --to-stdout -F kb.cpio", "", False),
    ("cpio -it -F kb.cpio", "", False),
    ("pax -rz -f kb.tgz", "", False),
    ("pax -z -f kb.tgz", "", False),
    ("gunzip -c kb.tgz", "", True),
    ("gzip -dc kb.tgz | tar -xO", "", True),
    ("cat kb.tgz | gunzip | tar -xO", "", True),
    ("gzcat < kb.tgz", "", True),
    ("gzip -c knowledge-base/a.md", "", False),  # compressed bytes of a note: its text all the same
    ("tar -czf ../out.tgz knowledge-base", "", False),
    ("unzip -p $HOME/Vault/kb.zip", "", True),
    ("unzip -p $ARCHIVE", "", False),  # a path the gate can't place
    ("cd backup && unzip -p ../kb.zip", "", True),
    # placed by its real path: a link into the vault spelled from outside it, and one that won't resolve
    ("unzip -p ../link.zip", "", True),
    ("tar -xOf ../link.tgz", "", True),
    ("bsdtar -xOf ../linkdir/kb.tgz", "", True),
    ("grep -a -Z TODO ../link.tgz", "", BSD),
    ("gzcat < ../link.tgz", "", True),
    ("unzip -p ../loop.zip", "", False),  # a link loop: can't place it
]
# The #822 security review's leaks at c4583807, one per form.
MUST_DENY += [
    # P1-P4: prefix options read getopt-style, env -S/-P, caffeinate, gstdbuf, xcrun, arch
    ("exec -la x cat knowledge-base/a.md", "", True),
    ("exec -cla x cat knowledge-base/a.md", "", True),
    ("exec -la x grep -r TODO .", "", True),
    ("noglob exec -la x cat context/x.md", "action-items", True),
    ("env -S 'cat knowledge-base/a.md'", "", True),
    ("env -S'cat knowledge-base/a.md'", "", True),
    ("env -S 'grep -r TODO' .", "", True),
    ("env -P /bin cat knowledge-base/a.md", "", True),
    ("caffeinate -t 5 cat knowledge-base/a.md", "", True),
    ("caffeinate -w 1 cat knowledge-base/a.md", "", False),  # waits on pid 1: not run here
    ("gstdbuf -oL cat knowledge-base/a.md", "", True),
    ("xcrun cat knowledge-base/a.md", "", False),
    ("xcrun --sdk macosx grep -r TODO .", "", False),
    ("arch -arm64 cat knowledge-base/a.md", "", False),  # runs only on Apple silicon
    ("arch -arch arm64 grep -r TODO .", "", False),
    # Q1: backslash-newline joins a word (main lets these through too)
    ("cat kno\\\nwledge-base/a.md", "", True),
    ("cat action-items/con\\\ntext/x.md", "", True),
    ("gr\\\nep -r TODO .", "", True),
    ("r\\\ng TODO", "", True),
    ("ca\\\nt knowledge-base/a.md", "", True),
    ("c\\\nat context/x.md", "action-items", True),
    ("ca\\\nt kno\\\nwledge-base/a.md", "", True),
    ("# x \\\ncat knowledge-base/a.md", "", True),  # a comment ends at the newline: joining it must not hide cat
    # Q2: ANSI-C quoting in the command word
    ("$'gr\\x65p' -r TODO .", "", True),
    ("$'c\\x61t' context/x.md", "action-items", True),
    # D1-D6: decompressing reads
    ("rg -za TODO kb.tgz", "", True),
    ("rg -za TODO backup", "", True),
    ("rg --search-zip -a TODO backup", "", True),
    ("grep -rZ -a TODO backup", "", BSD),
    ("grep -r --decompress TODO backup", "", False),
    ("zgrep -ra TODO backup", "", BSD),
    ("zgrep -ra TODO ../linkdir", "", False),  # BSD grep -r doesn't follow a linked root
    ("gzcat kb.gz", "", True),
    ("gunzip -c kb.gz", "", True),
    ("gunzip -c < kb.gz", "", True),
    ("gzip -dc backup/kbdump", "", True),
    ("gzcat backup/*", "", True),
    ("gunzip -c backup/*", "", True),
    ("gzcat backup/kb.t?z", "", True),
    ("f=kb.tgz; gzcat $f", "", True),
    ("echo kb.zip | xargs unzip -p", "", True),
    ("echo kb.tgz | xargs gunzip -c", "", True),
    ("zipgrep TODO kb.zip", "", True),
    # A1-A3: an archive or compressed copy written from files that include notes
    ("tar -cf - .", "", True),
    ("tar -cf - *", "", True),
    ("tar -cf - ..", "docs", True),
    ("tar -cf - ~/Vault", "docs", True),
    ('tar -cf - "$PWD"', "", True),
    ("tar -cf - -C ../.. Vault", "docs", True),
    ("pax -w .", "", True),
    ("tar -cf - context", "action-items", True),
    ("pax -w context", "action-items", True),
    ("tar -czf ../x.tgz .; tar -xOzf ../x.tgz", "", True),
    ("zip -qr ../x.zip knowledge-base; unzip -p ../x.zip", "", True),
    ("zip -qr ../x.zip .; unzip -p ../x.zip", "", True),
    ("ditto -c -k . ../x.zip; unzip -p ../x.zip", "", True),
    ("gzip -c context/x.md > ../x.gz; gzcat ../x.gz", "action-items", True),
    ("gzip -rc . | gunzip", "", True),
    ("echo knowledge-base/a.md | cpio -o", "", True),
    ("printf 'knowledge-base/a.md\\n' | pax -w", "", True),
    ("echo knowledge-base/a.md | tar -cf - -T -", "", True),
    ("echo knowledge-base/a.md | zip -q -0 - -@", "", True),  # -0: stored, not deflated
]


# The re-check's L1: a comment ends at its raw newline, a backslash before it and all (main leaks these too).
MUST_DENY += [
    ("true # \\\ncat context/x.md", "action-items", True),
    ("true #\\\ncat context/x.md", "action-items", True),
    ("echo ok # it's \\\ncat context/x.md", "action-items", True),
    ("true # \\\ncat k*/a.md", "", True),
    ("true # \\\ngrep -r TODO .", "", True),
    ("true # \\\ntar -cf - .", "", True),
    ("true # a \\\n # b \\\ncat context/x.md", "action-items", True),
]


# K4 (review of the agy runtime PR): macOS's own archivers and Python's archive modules copy a folder out of the vault
# as `tar -cf x.tar .` does, and Python's extract and list as `tar -x`/`tar -t` do. xar and pkgbuild never reached
# Python (the pre-filter didn't name them), and neither judge knew any of them.
MUST_DENY += [
    ("xar -cf ../x.xar --compression=none .; cat ../x.xar", "", True),
    ("xar -cf ../x.xar .", "", False),
    ("xar --compression none -cf ../x.xar context", "action-items", False),
    ("XAR -cf ../x.xar .", "", False),  # the disk folds case: XAR runs xar
    ("pkgbuild --root . --identifier x --version 1 ../x.pkg", "", False),
    ("pkgbuild --identifier x --version 1 --root=context ../x.pkg", "action-items", False),
    ("productbuild --root . / ../x.pkg", "", False),
    ("productbuild --content . ../x.pkg", "", False),
    ("python3 -m zipfile -c ../x.zip .; unzip -p ../x.zip", "", True),
    ("python3 -m zipfile -c ../x.zip .", "", False),
    ("python3 -m zipfile --create ../x.zip context", "action-items", False),
    ("python3 -m tarfile -c ../x.tar .; cat ../x.tar", "", True),
    ("python3 -m tarfile -vc ../x.tar .", "", False),
    ("python3 -I -m tarfile --cre ../x.tar .", "", False),  # argparse takes a long option's prefix
    ("python3 -m zipfile -e kb.zip ../out", "", False),
    ("python3 -m zipfile -l kb.zip", "", False),
    ("python3 -m tarfile -e kb.tgz ../out", "", False),
    ("python3 -m tarfile -t kb.tgz", "", False),
    ("python3 -m zipapp . -m a:b -o ../x.pyz; unzip -p ../x.pyz", "", True),
    ("python3 -m gzip -d < kb.tgz", "", True),
]
# K4, review round 1: a zipapp option cluster that ends in a value-taking letter, a module's `__main__`, the modules
# that run another module (nested too), the python names macOS installs with a suffix, macOS's other archivers
# (Apple Archive, disk images, flat packages) and jar.
MUST_DENY += [
    ("python3 -m zipapp -co ../x.pyz .", "", False),  # (zipapp needs an entry point to write: `-m`, below)
    ("python3 -m zipapp -cm a:b -o ../x.pyz .; unzip -p ../x.pyz", "", True),
    ("python3 -m zipapp -co ../x.pyz context", "action-items", False),
    ("python3 -m zipfile.__main__ -c ../x.zip .", "", False),  # a package (with a __main__) from 3.12
    ("python3 -m runpy zipfile -c ../x.zip .; unzip -p ../x.zip", "", True),
    ("python3 -m cProfile -m zipfile -c ../x.zip .; unzip -p ../x.zip", "", True),
    ("python3 -m cProfile -s time -m zipfile -c ../x.zip .", "", False),
    ("python3 -m profile -m zipfile -c ../x.zip .", "", False),
    ("python3 -m pdb -m zipfile -c ../x.zip .", "", False),
    ("python3 -m trace --trace --module zipfile -c ../x.zip .", "", False),
    ("python3 -m trace -t --mod zipfile -c ../x.zip .", "", False),  # argparse takes a long option's prefix
    ("python3 -m runpy cProfile -m tarfile -c ../x.tar .", "", False),
    ("python3 -m runpy runpy zipfile.__main__ -c ../x.zip .", "", False),
    ("python3-intel64 -m zipfile -c ../x.zip .", "", False),
    ("python3.11-intel64 -m tarfile -c ../x.tar .", "", False),
    ("python3-intel64 -c 'print(open(\"knowledge-base/a.md\").read())'", "", False),
    ("aa archive -d . -o ../x.aar", "", False),
    ("aa archive -d knowledge-base -o /tmp/x.aar", "", False),
    ("aa archive -o ../x.aar", "", False),  # no -d: the folder it runs in
    ("aa archive -D knowledge-base -o /tmp/x.aar", "", False),
    ("aa extract -i kb.zip -d ../out", "", False),
    ("hdiutil create -srcfolder . ../x.dmg", "", False),
    ("hdiutil create -srcfolder knowledge-base /tmp/x.dmg", "", False),
    ("hdiutil create -volname v -srcdir knowledge-base -ov /tmp/x.dmg", "", False),
    ("hdiutil makehybrid -o /tmp/x.iso .", "", False),
    ("hdiutil makehybrid -iso -joliet -o /tmp/x.iso knowledge-base", "", False),
    ("pkgutil --flatten . /tmp/x.pkg", "", False),
    ("pkgutil --expand kb.zip ../out", "", False),
    ("jar cf ../x.jar knowledge-base", "", False),
    ("jar cf ../x.jar .", "", False),
    ("jar -cf ../x.jar .", "", False),
    ("jar --create --file ../x.jar -C knowledge-base .", "", False),
    ("jar cvfm ../x.jar ../manifest.txt .", "", False),
    ("jar xf kb.zip", "", False),
    ("JAR cf ../x.jar .", "", False),
]
# K4, review round 2: runners nested any depth, aa's options before its verb, ipython's modules, jar's @argfiles,
# pythons named with a t or a w, and the cheap neighbours (hdiutil's image reads, aa patch, zipsplit, zipcloak).
MUST_DENY += [
    ("python3 -m runpy runpy runpy runpy runpy runpy runpy runpy runpy zipfile -c ../x.zip .", "", False),
    ("python3 -m runpy runpy runpy runpy runpy runpy runpy runpy zipfile.__main__ -c ../x.zip .", "", False),
    ("aa -v archive -d . -o ../x.aar", "", False),
    ("aa -v -v archive -d . -o ../x.aar", "", False),
    ("aa -x archive -o ../x.aar", "", False),
    ("aa patch -i kb.zip -d ../o -o ../x", "", False),
    ("ipython -m zipfile -- -c ../x.zip .", "", False),
    ("ipython3 -m tarfile -- -c ../x.tar .", "", False),
    ("jar @/tmp/args", "", False),
    ("jar cf ../x.jar @list", "", False),
    ("jar --create --file ../x.jar @list", "", False),
    ("jar --cr --fi ../x.jar .", "", False),  # long options by a unique prefix
    ("python3.13t -m zipfile -c ../x.zip .", "", False),
    ("python3t -m zipfile -c ../x.zip .", "", False),
    ("pythonw -m zipfile -c ../x.zip .", "", False),
    ("pythonw3 -m tarfile -c ../x.tar .", "", False),
    ("python3w -m tarfile -c ../x.tar .", "", False),
    ("python3.13t -c 'print(open(\"knowledge-base/a.md\").read())'", "", False),
    ("hdiutil attach kb.zip", "", False),
    ("hdiutil convert kb.zip -format UDTO -o /tmp/x", "", False),
    ("zipsplit -b /tmp kb.zip", "", False),
    ("zipcloak -O /tmp/x.zip kb.zip", "", False),
]
# K4, review round 3: an aa option the gate doesn't know (it may take `-d` as its value), hdiutil's read verbs past
# their options' values, a copy of python named python3-config, and pythons named with an m or a d.
MUST_DENY += [
    ("aa archive -src -d -D . -o /tmp/x.aar", "", False),
    ("aa archive -dst -d -D . -o /tmp/x.aar", "", False),
    ("aa archive -padding -d -D . -o /tmp/x.aar", "", False),
    ("aa archive -made-up -d docs -o /tmp/x.aar", "", False),
    ("aa patch -src . -dst /tmp/o -i /tmp/p.aar", "", False),
    ("hdiutil attach -mountpoint /tmp/m kb.zip", "", False),
    ("hdiutil convert -format UDZO kb.zip -o /tmp/b.dmg", "", False),
    ("hdiutil checksum -type SHA256 kb.zip", "", False),
    ("hdiutil udifderez kb.zip", "", False),
    ("hdiutil compact kb.zip", "", False),
    ("python3-config -m zipfile -c ../x.zip .", "", False),
    ("python3-config --prefix -m zipfile -c ../x.zip .", "", False),
    ("python3-config -c 'print(open(\"knowledge-base/a.md\").read())'", "", False),
    ("python3.7m -m zipfile -c ../x.zip .", "", False),
    ("python3.13td -m tarfile -c ../x.tar .", "", False),
]
# K4, review round 4: hdiutil's -encryption takes a cipher only if one follows, a file:// URL names the image it reads,
# and burn and makehybrid read the image they're given.
MUST_DENY += [
    ("hdiutil attach -encryption kb.zip", "", False),
    ("hdiutil imageinfo -encryption kb.zip", "", False),
    ("hdiutil attach -encryption AES-256 kb.zip", "", False),
    ("hdiutil attach file://$PWD/kb.zip", "", False),
    ("hdiutil imageinfo file://kb.zip", "", False),
    ("hdiutil convert file://$PWD/kb.zip -format UDZO -o /tmp/c.dmg", "", False),
    ("hdiutil attach file://localhost$PWD/k%62.zip", "", False),  # URL-decoded: kb.zip
    ("hdiutil attach weird://kb.zip", "", False),  # another scheme: judged as the path it spells
    ("hdiutil burn kb.zip", "", False),
    ("hdiutil makehybrid -o /tmp/x.iso kb.zip", "", False),
]
# K4, review round 5: a file:// URL the shell fills in may name any file, and makehybrid reads as an image whatever
# isn't a plain folder, whatever its name.
MUST_DENY += [
    ("hdiutil attach file://foo$PWD/kb.zip", "", False),
    ("hdiutil attach file://LOCALHOST$PWD/kb.zip", "", False),
    ("hdiutil attach file://$PWD/kb.zip#/../../../../../../tmp/x", "", False),
    ("hdiutil makehybrid -o /tmp/x.iso kb.dat", "", False),
    ("hdiutil makehybrid -o /tmp/x.iso kbnoext", "", False),
    ("hdiutil makehybrid -o /tmp/x.iso kb.sparsebundle", "", False),
]
# K4, review round 6: makehybrid -plistin takes its source from a plist on stdin, which the gate can't see; a
# path-valued option's file is copied in.
MUST_DENY += [
    ("hdiutil makehybrid -plistin < p.plist", "", False),
    ("hdiutil makehybrid -PLISTIN < p.plist", "", False),
    ("cat p.plist | hdiutil makehybrid -plistin", "", False),
    ("hdiutil makehybrid -copyright-file knowledge-base/a.md -o /tmp/x.iso docs", "", False),
]
# K4, review round 7: with stdin fed, a word the shell builds may be -plistin; a word it builds may be a jar @argfile.
MUST_DENY += [
    ("o=-plistin; hdiutil makehybrid $o < p.plist", "", False),
    ("o=-plistin hdiutil makehybrid $o < p.plist", "", False),
    ('export o=-plistin; hdiutil makehybrid "$o" < p.plist', "", False),
    ("hdiutil makehybrid $(echo -plistin) < p.plist", "", False),
    ("hdiutil makehybrid `printf %s -plistin` < p.plist", "", False),
    ("hdiutil makehybrid -plist{in,in} < p.plist", "", False),
    ("hdiutil makehybrid {-plistin,-quiet} < p.plist", "", False),
    ("hdiutil makehybrid -plisti? < p.plist", "", False),
    ("cat p.plist | hdiutil makehybrid $o", "", False),
    ("hdiutil makehybrid $o <<< x", "", False),
    ("o=-plistin; exec < p.plist; hdiutil makehybrid $o", "", False),  # stdin fed in another statement
    ("while :; do hdiutil makehybrid $o; break; done < p.plist", "", False),
    ("{ :; hdiutil makehybrid $o; } < p.plist", "", False),
    ("cat p.plist | { :; hdiutil makehybrid $o; }", "", False),
    ("f(){ hdiutil makehybrid $o; }; f < p.plist", "", False),
    ("o=-plistin; cat p.plist > >(hdiutil makehybrid $o)", "", False),  # a process substitution's stdin
    ('coproc hdiutil makehybrid $o; print -p "$(cat p.plist)"', "", False),  # a coprocess's stdin
    ("coproc hdiutil makehybrid $o; cat p.plist >&${COPROC[1]}", "", False),
    ("a=@list; jar cf ../x.jar $a", "", False),
    ("jar cf ../x.jar $(cat l)", "", False),
    ("jar cf ../x.jar {@list,}", "", False),
    ("jar cf ../x.jar x$a", "", False),  # unquoted, $a may split into a word of its own
]


@pytest.mark.parametrize(("command", "where", "zsh_reads"), MUST_DENY)
def test_a_read_zsh_runs_past_a_prefix_or_a_quote_is_denied(
    home: Path, command: str, where: str, zsh_reads: bool | str
) -> None:
    if zsh_reads is True or (zsh_reads == BSD and sys.platform == "darwin"):
        out = _zsh(home, command, where)
        assert out is None or MARK in out, out  # zsh really reads the note
    assert _reaches_python(command, str(home / "Vault" / where))
    assert _denied(_gate(home, command, where))


# What a run's ugrep reads (`grep TODO context` reads the folder; `-3` turns -r on) and plain zsh's BSD grep
# doesn't: judged as the same words without the prefix or the quotes are. #820 models the ugrep and denies them.
AS_UGREP = [
    ("noglob grep TODO context", "action-items", "grep TODO context"),
    ('"gr"ep -3 TODO', "", "grep -3 TODO"),
    ("g\\rep -3 TODO", "", "grep -3 TODO"),
]


@pytest.mark.parametrize(("command", "where", "plain"), AS_UGREP)
def test_a_ugrep_only_form_reaches_python_and_is_judged_as_written_plainly(
    home: Path, command: str, where: str, plain: str
) -> None:
    assert _reaches_python(command, str(home / "Vault" / where))
    assert (_gate(home, command, where) is None) == (_gate(home, plain, where) is None)


@pytest.mark.parametrize(("command", "where", "plain"), AS_UGREP)
def test_a_ugrep_only_form_is_denied(home: Path, command: str, where: str, plain: str) -> None:
    assert _denied(_gate(home, command, where))
    assert _denied(_gate(home, plain, where))


@pytest.mark.parametrize(
    "command",
    [
        "grep -n x file.py",
        "grep -rn TODO plugin",
        "grep -r --include='*.py' TODO .",
        "find plugin -name '*.py'",
        "noglob find plugin -name '*.py'",
        "nocorrect grep -n x file.py",
        "exec -a x grep -n x file.py",
        "gr''ep -n x file.py",
        "'grep' -rn TODO docs",
        "cat docs/a.md",
        "zcat app.log.gz",
        "grep -Z TODO app.log.gz",
        "zgrep TODO app.log.gz",
        "grep -rZ --include='*.py' TODO .",
        "zgrep -r --include='*.py' TODO .",
        "grep -r --include='*.md.gz' TODO .",  # no decompression: compressed bytes, no note's text
        'scripts/git-safe-commit.sh "don\'t" docs/a.md',
        "echo it''s fine",
        # archives outside the vault, compressed files that hold no note, archives written
        "unzip -p ../outside.zip",
        "unzip -p ../out-link.zip",  # a link that stays outside the vault
        "unzip -l ../outside.zip",
        "tar -xOf ../outside.tgz",
        "bsdtar -xOf ../outside.tgz",
        "grep -Z TODO ../outside.tgz",
        "gunzip -c app.log.gz",
        "gzip -dc < app.log.gz",
        "tar -czf ../out.tgz docs",
        "gzip -c docs/a.md > ../a.md.gz",
        # the review's false-deny sweep for the new rules
        "tar -czf ../d.tgz docs && tar -tzf ../d.tgz",
        "gzip -dc app.log.gz | head -1",
        "xz --version",
        "gzip -9 -k plugin/x.py",
        "zip -qr ../d.zip docs",
        "pax -w docs > ../d.pax",
        "grep -lZ TODO file.py",
        "zgrep TODO app.log.gz",
        "exec -la x grep -n x file.py",
        "env -S 'grep -n x file.py'",
        "env -P /bin grep -n x file.py",
        "caffeinate -t 1 grep -n x file.py",
        "echo hi # x\\\nls docs",
        "ls \\\n  docs",
        "printf 'a\\nb\\n'",
        "$'gr\\x65p' -n x file.py",
        # the re-check's false denies
        "zcat < app.log.gz",
        "gzcat < app.log.gz",
        "gzip -c knowledge-base/a.md > knowledge-base/a.md.gz",  # a copy into the KB, as tar's and zip's are
        "echo a \\\nb",
        # K4: the same archivers on folders and archives that hold no note
        "xar -cf ../d.xar docs",
        "pkgbuild --root docs --identifier x --version 1 ../d.pkg",
        "productbuild --root docs /Applications ../p.pkg",
        "python3 -m zipfile -c ../d.zip docs",
        "python3 -m zipfile -c ../d.zip file.py docs/a.md",
        "python3 -m zipfile -l ../outside.zip",
        "python3 -m zipfile -e ../outside.zip ../o",
        "python3 -m tarfile -c ../d.tar docs",
        "python3 -m tarfile -l ../outside.tgz",
        "python3 -m tarfile -e ../outside.tgz ../o",
        "python3 -m zipapp docs -m a:b -o ../d.pyz",
        "python3 -m gzip -d < app.log.gz",
        "python3 -m json.tool docs/a.md",
        # K4, review round 1: the same, on folders and archives that hold no note
        "python3 -m zipapp -co ../d.pyz docs",
        "python3 -m runpy zipfile -c ../d.zip docs",
        "python3 -m cProfile -m zipfile -c ../d.zip docs",
        "python3 -m trace --trace --module tarfile -c ../d.tar docs",
        # (python3-intel64, aa, hdiutil, pkgutil, jar and mkbom: test_kb_read_gate_other_readers, which doesn't run
        # them; an Intel python on an arm64 Mac without Rosetta hangs)
        # K4, review rounds 2 and 3: python3-config with its own flags prints build settings and runs no code
        "python3-config --prefix",
        "python3.12-config --includes",
        "python3.12-config --includes --ldflags --embed",
        "echo $(python3-config --includes)",
        "python3-config '--cflags'",
    ],
)
def test_an_ordinary_command_is_still_allowed(home: Path, command: str) -> None:
    out = _zsh(home, command)
    assert out is None or MARK not in out, out
    assert _gate(home, command) is None


@pytest.mark.parametrize(
    "command",
    [
        # (No grep here: every run grep goes to Python, the run's grep being ugrep: test_kb_read_gate_shell_shadows.)
        "ls plugin",
        "ls docs",
        "cat 'docs/a.md'",
        "ls docs\nls\tplugin",  # JSON's \n and \t are no backslash in the command
    ],
)
def test_a_command_with_no_inner_quote_stays_in_the_shell(command: str) -> None:
    assert not _reaches_python(command)


@pytest.mark.parametrize(
    "command",
    [
        "gr''ep -n TODO",
        'f"in"d docs',
        "r\\g x",
        "zgrep x a.gz",
        "bzcat a.bz2",
        "grep -iZ x a.gz",
        "grep -z x a",
        "egrep --decompress x a.gz",
        "unzip -p a.zip",
        "bsdtar -xOf a.tgz",
        "7z e -so a.7z",
        "ditto -x -k a.zip out",
        "cpio -i",
        "pax -r -f a.tar",
        "gunzip -c a.gz",
        "UNZIP -p a.zip",
        "xar -cf x.xar .",
        "Pkgbuild --root . --identifier x --version 1 x.pkg",
        "productbuild --root . Applications x.pkg",
        "python3 -m zipfile -c x.zip .",
        "python3-intel64 -m zipfile -c x.zip .",
        "python3.11-intel64 -m tarfile -c x.tar .",
        "aa archive -d . -o x.aar",
        "hdiutil create -srcfolder . x.dmg",
        "pkgutil --flatten . x.pkg",
        "jar cf x.jar .",
        "python3-config --prefix",  # Python judges it: a copy of python by that name runs code (review round 3)
        "python3-config -m zipfile -c x.zip .",
        "python3.7m -m zipfile -c x.zip .",
        "python3.13td -m zipfile -c x.zip .",
    ],
)
def test_an_inner_quote_or_a_decompressing_read_reaches_python(command: str) -> None:
    assert _reaches_python(command)


def test_a_continuation_still_joins_and_a_comment_keeps_its_newline() -> None:
    assert join_continuations("echo a \\\nb") == "echo a b"
    assert join_continuations("gr\\\nep -r .") == "grep -r ."
    assert join_continuations("true # x \\\ncat y") == "true # x \\\ncat y"  # cat runs: the comment ends there
    assert join_continuations("a#b \\\nc") == "a#b c"  # `a#b` is a word, no comment


@pytest.mark.parametrize("command", ["zgrep -r TODO docs", "grep -rZ TODO docs"])
def test_a_recursive_decompressing_search_of_a_vault_folder_is_denied(home: Path, command: str) -> None:
    """A known cost, failing closed: no KB note sits in docs/, but an archive could (no replayed run does this)."""
    assert _denied(_gate(home, command))
