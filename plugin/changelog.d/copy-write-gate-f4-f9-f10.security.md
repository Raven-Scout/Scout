- **scp and rsync remotes that can name this host are read in every spelling** (`engine/scout/kb/other_reads.py`;
  security review of #842, F9): a bracketed host (`[::1]:path`, `user@[::1]:path`) and scp's
  `scp://[user@]host[:port]/path`, which is judged as both `~/path` and `/path`.
