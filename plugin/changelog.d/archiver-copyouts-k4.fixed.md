- **A scheduled run can't copy the vault out with macOS's, Java's or Python's own archivers any more**
  (`engine/scout/kb/raw_read.py`, `engine/scout/kb/live_run.py`, `hooks/prefilter.sh`). The KB read gate refused
  `tar cf x.tar .` from the vault but let the same copy-out through as `xar -cf x.xar .`,
  `pkgbuild --root . … x.pkg`, `productbuild --root . / x.pkg`, `aa archive -d . -o x.aar`,
  `hdiutil create -srcfolder . x.dmg`, `hdiutil makehybrid -o x.iso .`, `pkgutil --flatten . x.pkg`,
  `jar cf x.jar .`, `python3 -m zipfile -c x.zip .`, `python3 -m tarfile -c x.tar .` and
  `python3 -m zipapp . -o x.pyz`, and an extract or listing of an archive in the vault as `aa extract`,
  `pkgutil --expand`, `jar xf|tf`, `python3 -m zipfile -e|-l` or `python3 -m tarfile -e|-l|-t` (and
  `python3 -m gzip -d`). Python's modules count however they are started: as a package's `__main__`
  (`-m zipfile.__main__`), behind a module that runs another (`-m runpy`, `-m cProfile -m`, `-m profile -m`,
  `-m pdb -m`, `-m trace --module`, nested too), or by the suffixed names macOS installs (`python3-intel64`,
  `python3.11-intel64`). Most of these never reached the Python gate: the shell pre-filter now sends xar,
  pkgbuild, productbuild, aa, hdiutil, pkgutil, jar and the suffixed pythons there, and the gate judges what each
  packs (the folders and files it archives) as tar's, and each archive it extracts or lists as `tar -x` and
  `tar -t`'s. The same archivers on folders and archives outside the KB are still allowed, and so is `mkbom`,
  whose bill of materials holds file names, modes and checksums but no note's text.
