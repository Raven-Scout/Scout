"""The KB read gate on what lands from an archive it can't read (a folder it makes unknown for the rest of the
command, live_run's PLANTED): removing it, or moving or linking the folder, an entry at its top or a folder above it,
reads nothing there and is allowed, but where that lands is unknown in turn, so a read through it is denied as one
below the folder would be. A symbolic link's source is judged from the link's folder too, and a glob that may name
the folder counts as naming it. A read, a copy, and a move or hard link of anything deeper are denied as before; so
are a copy, an archive or a recursive read of a folder above it (one that follows links, or hands on what it finds:
`grep -R`, `rg -L`, `find -L`, `find … -exec cp -RL {}`), and an interpreter handed a path there. The
archive's own path, read by the command that extracts it, was there before it ran."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_symlink_write_gate import _bash, _denied
from tests.unit.test_symlink_write_gate import home as home  # noqa: PLC0414 - the fixtures
from tests.unit.test_symlink_write_gate import scratch as scratch  # noqa: PLC0414
from tests.unit.test_symlink_write_gate import vault as vault  # noqa: PLC0414

# `/tmp/a.tar` and kin are never made: archives the gate can't read, so where they land is unknown.
ALLOWED = [
    # removing what landed, or the archive itself
    "tar -xf /tmp/a.tar -C {S}/s && rm -rf {S}/s",
    "cd {S} && tar -xzf a.tgz && rm a.tgz",
    "mkdir {S}/out && cp /tmp/a.tar {S}/out/ && tar -xf {S}/out/a.tar -C {S}/out",
    # moving or linking the folder, or an entry at its top
    "tar -xf /tmp/a.tar -C {S}/s && ln -s {S}/s {S}/latest",
    "tar -xzf /tmp/a.tgz -C {S}/out && mv {S}/out {S}/out2",
    "unzip -q /tmp/a.zip -d {S}/out && mv {S}/out/x.md {S}/x.md",
    # and reading elsewhere after it
    "tar -xf /tmp/a.tar -C {S}/s && mv {S}/s/x.md {S}/y.md && cat {S}/other.md",
    "tar -xf /tmp/a.tar -C {S}/w/x/y && mv {S}/w {S}/z && cat {S}/other.md",
    # a glob that can't name the folder, and an interpreter handed something else
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/d*/n.md",
    "tar -xf /tmp/a.tar -C {S}/s && python3 -c 'print(1)' {S}/other",
    # a recursive read of a folder above it that follows no link (the run's ugrep), or of another folder
    "tar -xf /tmp/a.tar -C {S}/s && grep -r kbnote {S}",
    "tar -xf /tmp/a.tar -C {S}/s && grep -R kbnote {S}/other",
    # what find finds above it, removed
    "tar -xf /tmp/a.tar -C {S}/s && find {S} -name s -exec rm -rf {} +",
    # a glob that can't name it: zsh's `[^s]` is `[!s]`, `<->` names digits only
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/[!s]/n.md",
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/[^s]/n.md",
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/[s]x/n.md",
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/<->/t/k/n.md",
]

# What lands at {S}/s; `t/k` in it may be a link to the KB.
X = "tar -xf /tmp/a.tar -C {S}/s"
# What lands three folders below {S}/w.
W = "tar -xf /tmp/a.tar -C {S}/w/x/y"

DENIED = [
    # a read, or a copy, below the folder
    "tar -xf /tmp/a.tar -C {S}/s && cat {S}/s/x.md",
    "tar -xf /tmp/a.tar -C {S}/s && cp {S}/s/x.md {S}/y.md",
    "cd {S} && tar -xzf a.tgz && cat x.md",
    # a read through where a move or link of it lands
    "tar -xf /tmp/a.tar -C {S}/s && mv {S}/s/x.md {S}/y.md && cat {S}/y.md",
    "tar -xf /tmp/a.tar -C {S}/s && ln -s {S}/s/x {S}/y && cat {S}/y",
    "tar -xf /tmp/a.tar -C {S}/s; ln {S}/s/x.md {S}/h; cat {S}/h",
    "tar -xf /tmp/a.tar -C {S}/s && mv {S}/s {S}/t && cd {S}/t && cat x.md",
    "tar -xf /tmp/a.tar -C {S}/s && mv {S}/s/x.md {S}/s/y.md {S}/d/ && cat {S}/d/y.md",
    # a move of something deeper is a read of it
    "tar -xf /tmp/a.tar -C {S}/s && mv {S}/s/sub/x.md {S}/y.md",
    # in a loop, the extract comes before the read on its next pass
    "for i in 1 2; do cat {S}/s/x.md; tar -xf /tmp/a.tar -C {S}/s; done",
    # a symbolic link's relative source resolves from the link's folder, not the command's
    X + " && ln -s s/t {S}/d && cat {S}/d/k/n.md",
    X + " && cd {S} && ln -s s/t d && cat {S}/d/k/n.md",
    X + " && ln -s ../s/t {S}/e/x && cat {S}/e/x/k/n.md",
    X + " && cd {S} && ln -s ./s/t d && cat d/k/n.md",
    # a glob that may name where it landed
    X + " && mv {S}/s/t {S}/d && cat {S}/d*/k/n.md",
    # a copy of a folder something unknown was moved into
    "mkdir {S}/a; cp -R {S}/a {S}/b; " + X + "; mv {S}/s/t {S}/a/t; cp -RL {S}/a docs/c",
    "mkdir {S}/a; " + X + "; mv {S}/s/t {S}/a/t; cp -R {S}/a {S}/c; cat {S}/c/t/k/n.md",
    # a move, link, copy or archive of a folder above it
    W + " && mv {S}/w {S}/z && cat {S}/z/x/y/t/k/n.md",
    W + " && ln -s {S}/w {S}/z && cat {S}/z/x/y/t/k/n.md",
    W + " && cp -R {S}/w {S}/c && cat {S}/c/x/y/t/k/n.md",
    W + " && cp -RL {S}/w docs/c",
    W + " && cd {S} && tar chf /tmp/o.tar w",
    W + " && zip -qr /tmp/o.zip {S}/w",
    # an interpreter handed it, whose program may move it
    X + " && perl -e 'rename shift, shift' {S}/s/t {S}/d && cat {S}/d/k/n.md",
    # a recursive read of a folder above it that follows links (`grep -R`, `rg -L`, `find -L`…)
    X + " && grep -R kbnote {S}",
    X + " && cd {S} && grep -R kbnote .",
    X + " && cd {S} && grep -R kbnote",
    X + " && echo {S} | xargs grep -R kbnote",
    X + " && grep -rS kbnote {S}",
    X + " && grep --dereference-recursive kbnote {S}",
    X + " && rg -L kbnote {S}",
    X + " && rg --follow kbnote {S}",
    X + " && find -L {S} -name a.md -exec cat {} +",
    X + " && find {S} -follow -name a.md -exec cat {} +",
    X + " && find -H {S} -name a.md",
    X + " && du -L {S}",
    X + " && ls -RL {S}",
    X + " && tree -l {S}",
    # find handing on what it finds above it
    X + " && find {S} -maxdepth 1 -name s -exec cp -RL {} docs/c \\;",
    X + " && find {S} -name s -execdir cp -RL {} /tmp/c \\;",
    X + " && find {S} -name s -ok cat {} \\;",
    X + " && fd s {S} -x cp -RL",
    # a folder whose own name has glob characters, and zsh's patterns
    "tar -xf /tmp/a.tar -C '{S}/[b]' && cat {S}/\\[b\\]/t/k/n.md",
    "tar -xf /tmp/a.tar -C '{S}/[b]' && cat '{S}/[b]/t/k/n.md'",
    X + " && cat {S}/[^e]/t/k/n.md",
    X + " && cat {S}/[^e]*/t/k/n.md",
    X + " && cat {S}/(s|x)/t/k/n.md",
    # a POSIX class fnmatch can't read (`[[:digit:]]` too: any class may match), and the disk's case
    X + " && cat {S}/[[:alpha:]]/t/k/n.md",
    X + " && cat {S}/[[:digit:]]/t/k/n.md",
    X + " && cat {S}/S/t/k/n.md",
    X + " && cat {S}/S/T/K/n.md",
    X + " && mv {S}/S/t {S}/d && cat {S}/d/k/n.md",
    "tar -xf /tmp/a.tar -C {S}/12 && cat {S}/<->/t/k/n.md",
    "tar -xf /tmp/a.tar -C {S}/12 && cat {S}/<1-20>/t/k/n.md",
]


@pytest.mark.parametrize("form", ALLOWED)
def test_removing_or_moving_what_landed_reads_nothing(vault: Path, scratch: Path, form: str) -> None:
    command = form.replace("{S}", str(scratch))
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize("form", DENIED)
def test_a_read_through_what_landed_is_denied(vault: Path, scratch: Path, form: str) -> None:
    _denied(_bash(vault, form.replace("{S}", str(scratch))))
