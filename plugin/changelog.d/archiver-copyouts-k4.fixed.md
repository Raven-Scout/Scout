- **A scheduled run can't copy the vault out with macOS's, Java's or Python's own archivers any more**
  (`engine/scout/kb/raw_read.py`, `engine/scout/kb/live_run.py`, `engine/scout/kb/program_reads.py`,
  `hooks/prefilter.sh`). The KB read gate refused `tar cf x.tar .` from the vault but let the same copy-out
  through as `xar -cf x.xar .`, `pkgbuild --root . … x.pkg`, `productbuild --root . / x.pkg`,
  `aa archive -d . -o x.aar`, `hdiutil create -srcfolder . x.dmg`, `hdiutil makehybrid -o x.iso .` (and of a disk image, whatever its name),
  `pkgutil --flatten . x.pkg`, `jar cf x.jar .` (and `jar @argfile` and `hdiutil makehybrid -plistin`, whose contents the gate can't see, however the shell builds the word),
  `python3 -m zipfile -c x.zip .`, `python3 -m tarfile -c x.tar .` and `python3 -m zipapp . -o x.pyz`, and an
  extract or listing of an archive in the vault as `aa extract`, `hdiutil attach|convert|burn|udifderez` (a `file://` image URL included, whatever its host or fragment), `pkgutil --expand`,
  `jar xf|tf`, `zipsplit`, `zipcloak`, `python3 -m zipfile -e|-l` or `python3 -m tarfile -e|-l|-t` (and
  `python3 -m gzip -d`). Python's modules count however they are started: as a package's `__main__`
  (`-m zipfile.__main__`), behind a module that runs another (`-m runpy`, `-m cProfile -m`, `-m profile -m`,
  `-m pdb -m`, `-m trace --module`, nested to any depth), from `ipython -m`, or by the other names a python goes by
  (`python3-intel64` and `python3.11-intel64` as macOS installs them, `python3.13t`, `python3.7m`, `pythonw`, and a
  copy of python named `python3-config`); `python3-config` given only its own flags (`--prefix`, `--includes`, …)
  stays allowed. An `aa` option the gate doesn't know denies, since it may take the folder as its value. Most of these never reached the Python gate: the shell pre-filter now sends
  xar, pkgbuild, productbuild, aa, hdiutil, pkgutil, jar, zipsplit, zipcloak, ipython and those pythons there, and
  the gate judges what each packs (the folders and files it archives) as tar's, and each archive it extracts or
  lists as `tar -x` and `tar -t`'s. The same archivers on folders and archives outside the KB are still allowed,
  and so is `mkbom`, whose bill of materials holds file names, modes and checksums but no note's text.
