- **A scheduled run may use `git check-ignore` and `git check-ref-format`** (`engine/scout/kb/git_allow.py`). The
  50-run gate replay showed a run asking `git check-ignore -q <path>`, refused as "git form not allowed in a run".
  Both print names only: `check-ignore` the paths given and, with `-v`, the rule that matched (file, line,
  pattern), never a file's content; `check-ref-format` reads no file. `check-ignore` takes `-q`/`--quiet`,
  `-v`/`--verbose`, `-n`/`--non-matching`, `--stdin`, `-z` and `--no-index`, and its paths are names, as
  `ls-files`'s are; what `--stdin` is fed is judged where it comes from (`< note.md` is a read of the note).
  `check-ref-format` takes `--normalize`, `--allow-onelevel`, `--no-allow-onelevel`, `--refspec-pattern` and
  `--branch`. `git check-attr` stays refused: it prints the words of an attributes file's matching lines, and git
  follows a link at `info/attributes`.
