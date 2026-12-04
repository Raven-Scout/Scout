- In a scheduled run, the KB read gate now judges what an interpreter's program reads: `python3 -c`,
  `ruby -e`/`-n`/`-p`, `node -e` (and Bun, Deno), `php -r` (and `-B`/`-R`/`-E`), `lua -e`, `Rscript -e`, ipython,
  groovy, expect, tclsh, jshell and swift, and a program read from stdin (`python3 - <<EOF`, `echo '…' | python3`).
  A read call (`open()`, `Path(…).read_text()`, `File.read`, `fs.readFileSync`, `file_get_contents`, `io.open`,
  `readLines` and kin), a copy out, a shell-out (`subprocess.run`, `os.system`, backticks, `execSync`) or the
  program's operands (`sys.argv`, `ARGF`) that reach a note are denied, as is a path that starts in a KB folder.
  A loop over a list, a dict (its keys, values or items) or a list of tuples of paths is judged by those paths; one
  over a listing of a folder it spells (`glob.glob("…")`, `Path(…).glob/rglob/iterdir`, `os.walk`, `os.listdir`
  joined to its folder) by that folder, so a program that lists KB notes and writes each back is an edit (recorded)
  and one that only reads them is denied. A program that writes to its one operand (`open(sys.argv[1], "w")`)
  rewrites it in place, as `ruby -i` does. Text through the program's own functions is followed.
- It fails closed: a program whose text names the KB anywhere the gate doesn't judge as a path (an alias, `exec`,
  code inside an f-string or a template literal, an escaped literal like `"\x6bnowledge-base"`, a comment) is denied.
  A Python literal that is only ever text is the exception: a KB name in what the program writes, prints or compares
  (`s.replace("[[old]]", "[[knowledge-base/x]]")`, a line it inserts) is no read. The gate shows that on Python's own
  syntax tree, and only for a program that runs nothing, opens no path it builds, uses no lambda, `getattr` or
  `__builtins__`, and calls nothing through an import outside a short list; a use counts only when every other
  argument of that call is text too. A literal that reaches any other call (`from subprocess import run`, `zipfile`,
  `import os as o; o.replace(…)`, `xs.sort(key=o.system)`, `re.sub(…, lambda m: …, s)`) is denied.
  So is a module (`python3 -m json.tool`), a `-r`/`-l` library or php's `auto_prepend_file` that names a KB file,
  `sqlite3`'s `readfile()`, and a program built by the shell (`python3 -c "$(…)"`) or piped in from something the
  gate can't read, when the command names the KB. Otherwise those, and any path a program builds at run time
  (code in an f-string's `{…}` that opens something included), are recorded as `program_path` and allowed. So is a
  call the gate's scan doesn't model that may open what it's handed (`io.open_code(x)`, `__builtins__.open(x)`,
  `netrc.netrc(x)`, `ConfigParser().read(x)`, `xs.sort(key=io.open_code)`): fail closed, recorded.
  `uv run`, `poetry run`, `pipx run` and kin are read through.
- A script file an interpreter runs is judged as a file. Scout's own is trusted, allowed and recorded as
  `program_path:trusted_script`: a file of the plugin (not under its virtualenvs), or a vault copy of one the plugin
  installs (`knowledge-base/ontology/parser.py`, `scripts/kb-shard-log.py`…), unchanged from the plugin's template or
  from what bootstrap last rendered, with no module beside it that the plugin didn't put there and the script would
  import (a name it imports, any standard-library name, `sitecustomize`; any at all when its imports can't be read).
  It is trusted only run bare (`python3 <script> args`, or under a plain `timeout`, `nice` or `time`, but not
  `time -o FILE`): not
  with an interpreter flag (`-i`, `-X`, `-m pdb`), a prefix (`env`, `uv run`), an environment that picks the code
  Python loads (`PYTHONPATH`, `PYTHONSTARTUP`, `PYTHONUSERBASE`…), anything on stdin, a substitution, or after a step
  of the same command that may have written it or a module beside it. Run after one of the vault's own scripts in the
  same command, it is still trusted, and recorded as `program_path:trusted_after_vault_script`. Given a KB note and a
  path outside the KB (`render.py <note> docs/out.html`, `> docs/out.txt`), it is denied as the copy out it is.
- A run's own script, outside the vault and the plugin (`python3 /tmp/x.py <note>`, `sh x.sh <note>`), is read and
  judged as the program it is (as `-c` text would be), with its operands. Only when the gate can't read it (too big,
  not text, or a step of the same command may have written it first) is a KB note handed to it recorded as
  `script_kb_operand`, not denied: what the script does with it isn't in the command. The script is recorded as
  `program_path:run_script`. A program's KB operand it never reads is recorded as `script_kb_operand` too, and one
  that imports a module is denied when that module could come from a folder the run can write (`PYTHONPATH`, or the
  current folder unless `-I`/`-P`). `DENY_UNRESOLVED_READS` or `DENY_INTERPRETER_KB_EDITS` denies it. A script in the KB, in
  the vault, or of the plugin run another way, given a KB note, is denied as before; one in the vault is recorded as
  `program_path:vault_script`. Each script is recorded once per run while its content stays the same, kept as hashes
  in the owner's store (`~/.local/state/scout/scout-kb-read-gate-scripts.json`, or `$SCOUT_STATE_DIR` when the hook's
  environment sets it; runs can't write it, and it is never kept in the vault).
- What that trust rests on can't be written by a run: bootstrap's record of what it rendered
  (`.scout-state/last-rendered/`), the vault copies of the plugin's scripts (`action-items/render.py`,
  `knowledge-base/ontology/__init__.py`; `parser.py` stays the vault's to grow, and isn't trusted once it does), and
  Python's user site-packages (`~/Library/Python`, `~/.local/lib`), whose `usercustomize.py` and `.pth` files run in
  every `python3` a run starts.
- A program that reads a KB note and writes only into the KB (an edit in place, `ruby -i -pe`, `perl -pi -e`
  included), or that edits KB notes and vault files in place (each file it reads it writes back, and each it writes
  outside the KB it read), is allowed and recorded as a `kb_read_gate.kb_edit` event:
  `{"mode", "targets", "non_kb_targets", "unplaced_targets", "prints"}`, counts only, no paths. `non_kb_targets`
  counts the files outside the KB it rewrote alongside the notes, which may now hold what it read there;
  `unplaced_targets` is 1 when it also writes a path it builds at run time; `prints` is 1 when it also prints. An
  edit is judged last: only a program that does nothing else the gate can't account for (no other KB read it doesn't
  write back, no built path or command, no copy, link, network call or `eval`) is an edit; anything else is judged
  as the read it is. An empty append to a note doesn't make a read of it an edit, and a write outside the KB never
  counts as an edit's KB target. `DENY_INTERPRETER_KB_EDITS` in `scout/hooks/kb_read_gate.py`, off
  for now, denies them all. The variable, literal and pathlib spellings of the same edit are judged the same,
  `ruby -i`/`perl -pi` over a note and a vault file is an edit too, and so is a program that writes to its operands
  when every one is a KB note. A program that reads a note and writes outside the KB anything but a file it edits in
  place is denied as the copy it is: to one of its operands when one is outside the KB, to a path it builds in a
  folder it spells outside the KB, or only to a path it builds. Listing
  a KB folder (`os.listdir`, `os.scandir`, `glob`, `Path.iterdir`, `os.walk`, `Dir.glob`, `fs.readdirSync`,
  `list.files`), there or after a `chdir` into it, is denied as `ls knowledge-base` is; testing a name
  (`os.path.exists`) is allowed, as `test -e` is.
- The gate's Python lexer keeps a backslash-escaped quote inside a triple-quoted string (`"""…\""""`): it ended the
  string one character early, so every string after it was misread.
- `mv`, `ln` (hard or symbolic) and `link` with a KB source and a target outside the KB are denied in a run, through
  brace lists and `xargs` input too. A hard link is the note's own file under another name, so no later read of it
  could be caught.
- Planting a link into the KB is denied in a run, wherever the link lands: `ln`, `ln -s`, `gln`, `link`, `cp -l`,
  `cp -s` and `cp -al` whose target is in or above a KB folder (`ln -s ../knowledge-base docs/kb`, `ln -s .. up`,
  `ln -s ../../Vault x`, `ln -s ../kn* x`, a relative target judged from the link's folder too), and a copy or link
  of a folder (`cp -R`, `cp -RL`, `rsync -a`/`-rL`, `ditto`, `ln -s DIR`) or an extracted archive that holds such a
  link. A later `cat docs/kb/a.md` never reaches the gate (the shell pre-filter can't see links), so the planting
  is what's denied. A folder copy the gate can't look through (past 5,000 entries) is denied, and each folder is looked
  through once per command. An archive it can't read makes where it lands unknown from the next step of the command
  on: a read or a copy below it there is denied, and so is a glob that may name it (`cat d*/…`, zsh's `[^e]`,
  `<1-20>`, `(a|b)` and POSIX classes, a name in another case, and a folder whose own name has glob characters), an
  `mv` or hard `ln` of anything deeper than its top, a copy or an archive of a folder above it (`cp -R w c`, `tar c
  w`, `zip -r`), a recursive read of one that follows links or hands on what it finds (`grep -R`, `rg -L`, `find
  -L`, `du -L`, `ls -RL`, `tree -l`, `find w -exec cp -RL {} …`, `fd -x`), and an interpreter handed a path in or
  above it (`perl -e 'rename shift, shift' s/t d`). A `grep -r` that follows no link is still allowed. Removing
  what landed is allowed, and so is an `mv` or `ln` of the folder, an entry at its top or a folder above it, or a
  symbolic link to anything in it, but where that lands is unknown in turn, so a read through it is denied (`mv
  s/x.md y.md && cat y.md`, `ln -s s/x y; cat y`, `mv s t; cd t; cat x.md`, `mv w z; cat z/x/y/…`). A symbolic link's
  relative source is judged from the link's folder as well as the command's. An interpreter's
  symbolic or hard link calls (Python's `os.symlink`/`os.link`/`Path.symlink_to`, Ruby's `File.symlink`, Node's
  `fs.symlinkSync`, Perl's `symlink`/`link`, PHP's `symlink`) are judged the same way, the target from the link's
  folder too, and denied when the gate can't resolve them. The shell pre-filter now also
  sends `link` and GNU's `gln`, `gcp`, `gmv`, `glink` and `ginstall` to the gate.
- A process an interpreter starts from an argument list is judged as the command it runs, as the shell's form would
  be: Python's `subprocess.run([...])` and kin, `os.execv*`/`os.execl*`, `os.spawn*`, `os.posix_spawn*`,
  `pty.spawn`, `"…".split()` and `shlex.split("…")` (each by its own argument layout), Ruby's
  `system([cmd, argv0], …)`, Perl's `exec {PROG} LIST`, and Node's `spawnSync`/`execFile`. One built at run time
  (from variables, joins or its operands) is denied when the command names git, a KB path or a protected file, and
  recorded as `program_path` otherwise.
- More of a Python program's text is followed as text, so a program that edits the day's action items or KB notes by
  plain string handling is allowed or recorded, not denied. Python's own exception classes take text
  (`raise SystemExit("… " + p)`), a regular expression flag is a plain value (`flags=re.M`), the items, values and
  keys of a dict of text are text, and `sorted`/`min`/`max` keep text with keywords whose values are text
  (`reverse=True`; never `key=`). Each counts only while the name is Python's own, not imported or rebound. A tuple
  assignment of plain values (`a, b = sys.argv[1], sys.argv[2]`) gives each name its value; one the gate can't
  split (`a, b = f()`) is still a path it builds. A call through a name imported under another
  (`from io import open as oo`, `from builtins import (open as b)`, `from linecache import getlines as g`) is
  judged as the call it is, so one that reads a path built at run time is recorded, not missed.
- The KB read gate's deny for a shell or interpreter read now also says how to check a note's line lengths and the KB's
  other rules: stage it and run `scripts/scoutctl kb lint --staged`.
