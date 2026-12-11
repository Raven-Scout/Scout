- **A scheduled run can't copy the vault out with macOS's or Python's own archivers any more**
  (`engine/scout/kb/raw_read.py`, `engine/scout/kb/live_run.py`, `hooks/prefilter.sh`). The KB read gate refused
  `tar cf x.tar .` from the vault but let the same copy-out through as `xar -cf x.xar .`,
  `pkgbuild --root . … x.pkg`, `productbuild --root . / x.pkg`, `python3 -m zipfile -c x.zip .`,
  `python3 -m tarfile -c x.tar .` and `python3 -m zipapp . -o x.pyz`, and an extract or listing of an archive in the
  vault as `python3 -m zipfile -e|-l` or `python3 -m tarfile -e|-l|-t` (and `python3 -m gzip -d`). xar and pkgbuild
  never reached the Python gate: the shell pre-filter now sends xar, pkgbuild and productbuild there, and the gate
  judges what each packs (xar's operands, the `--root`, `--component`, `--scripts` and other folder options of
  pkgbuild and productbuild, the files `-c` archives, zipapp's source) as tar's, and each archive Python's modules
  extract or list as `tar -x` and `tar -t`'s. The same archivers on folders and archives outside the KB are still
  allowed.
