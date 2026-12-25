# Vault note reads denied by the run sandbox, with a kb broker (spike)

Status: **partly shipped** (checked against `main` on 2026-12-25). The spike of 2026-12-17, with a throwaway
prototype in #1089 (closed, not merged). The text below is the spike's own, unchanged but for the answers in §12.

- **On `main`:** §8 steps 1 and 2, the run broker's `kb` verbs and the phases' move from vault git to
  `scoutctl kb` (#1147, #1151, #1189), and counting direct note reads, off by default (#1165, #1218).
- **Not built:** the read denial itself (§5.1, §5.2; `run_only_rules` in `scout/sandbox/broker.py` returns no
  rules yet).
- **Where `main` differs from the text, `main` is right.** The broker runs a `kb` verb in a fresh process under the
  run's own sandbox profile, not outside the sandbox (§5.4), and also refuses `--schema`. The switch takes
  `off` or `shadow`, not `deny` (§5.5). The counting also covers `meetings/` and `action-items/meeting-prep/`
  (§5.1). `scout/sandbox/note_reads.py` on `main` holds the counting rules, not the prototype's (§11).

Follows Phase 1c (spec `2026-11-15-run-write-sandbox-design.md`) and Phase 1d (spec
`2026-11-16-run-brokers-design.md`), and the brokers that came after them (engine push #837, engine
clone #844). Roadmap item of 2026-12-17: deny vault-note reads to runs at the OS sandbox level, and
keep the shell parser as a second layer.

## 1. Why

A scheduled run may read the knowledge base only through `scoutctl kb`, because that is the one
place that applies a note's privacy label, refuses what the run's reader may not see and writes the
audit line (#453). Today that rule is enforced by the kb-read gate, a PreToolUse hook that parses
every shell command a run makes (`hooks/prefilter.sh` → `scout/hooks/kb_read_gate.py` →
`scout/kb/live_run.py` and friends). A parser has to know every way a shell, an interpreter or a
tool can read a file, and there are always more: each month has brought dozens of changes for
shell forms it had to learn.

The run already executes inside a macOS `sandbox-exec` profile (1c) that the kernel enforces for
every process under the agent, whatever program it is. 1c uses it for writes; it already uses it for
a few reads too (the secrets, the note index, the agents' inbox copies). This spike asks whether the
same profile can refuse reads of the notes themselves, so that a shell form the parser doesn't know
is refused by the kernel anyway, and what that costs.

**Answer: yes.** The kernel refuses the reads cleanly (§3), and `scoutctl kb` keeps working once it
asks a broker outside the sandbox, the way commits, pushes and clones already do (§5.4). The
prototype proves both. The cost is in what runs do today besides `scoutctl kb`: they Read and Edit
notes with the agent's own file tools, and they run read-only git in the vault. §5.2 keeps the
first working by sparing the agent's own process; §7 lists the rest.

## 2. Goals, non-goals

Goals:

1. No process in a scheduled run reads a note's text except through `scoutctl kb`, enforced by the
   kernel: not a shell command, an interpreter, a search tool, a hook or an MCP server the agent starts.
2. `scoutctl kb` keeps its interface, output, labels, reader scopes and audit line, served by a
   broker outside the sandbox.
3. Runs keep working: every phase still does its job (§7), with the changes listed there.
4. The shell parser stays, as a second layer and as the clear in-transcript message when a read is
   refused (§9).

Non-goals:

- Writes. 1c already decides what a run may write; this changes nothing there except that a note
  can no longer be renamed, deleted or hard-linked by a run's subprocess (§5.1).
- What the agent does with text it read *through* `scoutctl kb` or a labelled Read: that stays with
  the outbound checks (`kb check-outbound`, the pre-commit privacy lint, the outbound gate).
- The network. A run reaches the network (by design); copies of the vault elsewhere are out of scope
  for a file sandbox. §10 notes it.
- Interactive sessions. Only scheduled runs are sandboxed; the owner's own sessions are untouched.

## 3. What the spike measured (macOS 26, `sandbox-exec`)

Throwaway probes on scratch folders with made-up notes, then the prototype's tests (§11).

| Probe, under `(deny file-read-data (subpath <vault>/knowledge-base))` | Result |
|---|---|
| `cat`, `head`, `grep -r`, Python `open()`, a shell's own `$(<file)` read | refused, `Operation not permitted` |
| `ls` of a folder of notes | refused (listing a folder is a `file-read-data` of the folder) |
| `stat`, `test -f` | allowed (metadata only) |
| a hard link to a note, made from inside | refused by the kernel with no extra rule |
| a symlink to a note, then read through it | refused (the kernel checks the resolved path) |
| `mv` or `rm` of a note, of its folder, or of a folder above them | allowed by a read rule alone; refused once `file-write-unlink` is denied on the trees and every folder above them (§5.1 rule 3) |
| writes in place (`>>`, create a new note) | unchanged, allowed |
| an atomic save (temp file + rename over the note) by a subprocess | refused once `file-write-unlink` is denied; allowed for the spared agent process (§5.2) |
| `(require-not (process-path <exe>))` on the read and unlink denies | parses and works: that executable's own process reads and renames notes; its children (`cat`, a shell's `mv`, Python) are refused |
| `(deny process-exec (literal <exe>))` unless the exec comes from `sandbox-exec` or `<exe>` itself | works: a shell inside can't start a second copy of the spared executable, by path or by a copy of it |
| `(allow file-read-data (with report) …)` | parses and allows; whether and where it logs was not checked |

Facts about the agent CLIs on the build machine, read from the files without running them:
`claude` is a signed native Mach-O executable with the hardened runtime, built with an embedded
JavaScript runtime and an embedded search tool; `codex` and `gemini` start as Node scripts; `agy` is
a native executable. §5.2 depends on these.

## 4. How a run reads notes today

- The run's reader is `autonomous` (`SCOUT_MODE` set, `scout/kb/reader.py`), which `scoutctl kb`
  shows every note to, labelled. `agent:*` readers see nothing; `delegate:<id>` readers see their
  view (`scout/delegate_view.py`).
- `scoutctl kb …` runs inside the run's sandbox as a child of the agent, reads the notes itself,
  prints them with their label and appends to `.scout-logs/kb-reads.jsonl` (`scout/kb/read.py`
  `audit`).
- The kb-read gate denies shell, Grep and Glob reads of `knowledge-base/`, `knowledge_base/` and
  `action-items/context/` (`scout/kb/raw_read.py` `KB_DIRS`) and of the index `knowledge-base.md`.
- **Read stays allowed** (Edit needs it): the `kb-read-label` PostToolUse hook tells the session the
  note's label. The phases say so: "Read/Edit on a file you are changing is fine" (`phases/core/privacy.md`).
  Runs append the session-log row with Edit/Write and edit project pages, topic notes and context
  notes in place; `scoutctl kb edit` exists for edits by rule.
- The 1d survey of 50 runs counted read-only git in the vault: `log` 277, `status` 110, `show` 69,
  `grep` 37, `diff` 26.

## 5. Design

### 5.1 What the profile adds

Appended after the run's 1c/1d profile, so it wins (SBPL: last match wins). Built outside the
sandbox at launch, like the rest of the profile, by a new `scout/sandbox/note_reads.py` (the
prototype's module of that name):

1. **No reads of the note trees:** `(deny file-read-data (subpath …))` for each of the trees,
   in every spelling `_forms` gives (resolved and as spelled): `knowledge-base/`, `knowledge_base/`,
   `action-items/context/`, and `(literal …)` for `knowledge-base.md`. Plus the folders the privacy
   policy marks private or local-only *by path* (§12 Q3), read from the policy at launch.
2. **No reads of the vault's git dir(s):** its objects hold every note and its history, so the whole
   git dir is read-denied, worktree git dirs too (`hook_paths.git_dirs`). Read-only git in the vault
   moves to the broker (§5.4, §7).
3. **A note keeps its path** (rule 1 is by path): no renames or deletes,
   `(deny file-write-unlink (subpath …))` on the trees, and `(literal …)` on every folder above
   them up to `/` (1c already does this for its protected roots). Hard links need no rule (§3).
4. Metadata stays readable (`stat`, `test -f`): the gate's `kb stat` replacement stays useful, and
   nothing in a file's metadata is note text.

Writes are as 1c has them: a run may still create a note and overwrite one in place.

### 5.2 The agent's own process (recommended for Claude Code runs)

Rules 1–3 can spare one executable: the agent CLI's own, resolved at launch.

```
(deny file-read-data (require-all (subpath "<vault>/knowledge-base") (require-not (process-path "<agent>"))))
(deny file-write-unlink (require-all (subpath "<vault>/knowledge-base") (require-not (process-path "<agent>"))))
(deny process-exec (require-all (literal "<agent>")
  (require-not (process-path "/usr/bin/sandbox-exec")) (require-not (process-path "<agent>"))))
```

The agent's in-process tools (Read, Edit, MultiEdit, Write, its subagents) then work on notes as
today, still labelled and gated by the hooks; every process it starts (Bash and everything under it,
hooks, MCP servers, `scoutctl`) is refused. That is exactly the surface the shell parser covers
today, and the surface its monthly changes come from. The last rule stops a process inside from
starting a second copy of the agent and so becoming it; `sandbox-exec` (the launcher) and the agent
itself (its own helpers) may.

What makes this safe or not is the agent executable, so it is allowed per runtime, by a check at
launch, never by default:

- **Signed, hardened runtime**, so nothing can be injected into it (no `DYLD_*` insertion, no
  attaching to its task port without a debugger entitlement). Checked with `codesign` at launch.
- **No way for a request to make it run code it is given.** An executable that embeds a script
  runtime may have a switch that turns it into that runtime; the launcher must start it with an
  environment that can't set such a switch, and the exec rule above keeps anything inside from
  starting it with another. This is the one assumption that needs re-checking per agent version,
  so the launch self-test (§5.5) checks it with that version.
- **Its file tools run in its own process.** For Claude Code they do.
- A **Node-script runtime** (`codex`, `gemini` as installed here) can't be spared: its process is
  `node`, and sparing `node` would spare every `node -e` a shell runs. Such a runtime runs with
  §5.1 alone (§5.3). `agy` needs its own assessment.

What the agent's process writes elsewhere (its transcripts, its edit history) is note text it read
through its own labelled tools; §10 covers those copies.

### 5.3 Without the exemption (other runtimes; a later option for Claude)

Every process is refused, the agent's included. A run then reads notes with `scoutctl kb read` and
changes them with `scoutctl kb edit` (both through the broker), and creates new notes with Write.
The agent's Read/Edit of an existing note fails with a permission error. This is the stronger
shape, and the only one for runtimes §5.2 can't spare, but it changes how every phase edits notes
(§7), so it needs the KB-writing eval (`scripts/eval.sh kb-gate`) before it is the default.

### 5.4 The kb broker

The run broker (`scout/sandbox/broker.py`, one per run, outside the sandbox, on a 0700 unix socket)
gets a `kb` verb. The prototype has `kb_read` only.

- **Client:** `scoutctl kb <verb> …` in a sandboxed run with `SCOUT_RUN_BROKER` set hands over to the
  broker (the prototype hooks `kb read`; the build hooks `_kb_run` in `scout/cli.py`, the one place
  every `kb` verb passes). It sends the verb and its arguments, and stdin where the verb reads it
  (`kb edit --ops -`); it prints the reply's stdout and stderr and exits with its code. With no broker
  answering it fails (exit 1) and never reads the note itself (the kernel would refuse it anyway).
  Never queued: a read has no use after the session.
- **Broker:** runs the verb outside the sandbox, as `scoutctl kb` would, with
  - the **reader the broker was started with** (the wrapper's `SCOUT_MODE`/`SCOUT_READER`, which a
    run can't change), which a request's `--reader` may only narrow (`resolve_reader`, the same rule
    as today: the prototype refuses `--reader owner` from an `autonomous` run, and a client's own
    `SCOUT_READER` never reaches the broker);
  - the **broker's vault**, never one the request names: `--repo` and `--kb-root` are refused, as
    `_scheduled_vault` already pins a run's vault for `kb edit`;
  - an **allowlist of verbs** (the read verbs `files`, `search`, `read`, `stat`, `resolve`, `query`,
    `related`, `entity`, `name-lookup`, `delta`, `validate`, `stats`, the graph verbs, `edit`,
    `check-outbound`, `check-query`, `lint --staged`) and no verb that writes outside the vault
    (`export` to a file, `install-hook`, `share`);
  - the **same code**: `cmd_read` and friends, so labels (`[private] …`, `"visibility"`), the
    delegate view (`root_for`), the denials (exit 3) and the audit line are today's, now with the
    run's id beside it.
- **Process model:** the prototype calls `cmd_read` in the broker's process. The build should run
  the verb in a worker, like the engine verbs, so a read never waits behind a commit, and in a
  subprocess per call if in-process state turns out to leak between calls (a call costs a Python
  start either way, as it does in-session today).
- **Replies:** today's replies are one JSON line, each output cut to its last 12,000 characters. A
  note is longer than that, so a kb reply is sent whole up to a cap (the prototype: 8 MiB, refused
  above, never cut); the build should frame it as a stream.
- **Labels for hooks:** the `kb-read-label` and `front-page-reads` hooks run inside the sandbox and
  classify a note from its frontmatter. Refused the read, they would label every note private (the
  safe default). They get a `label` verb (labels only, no text), or read the label cache the
  broker keeps outside the trees.

### 5.5 Launch, switch, health

- The profile is built by `scout.sandbox.launch.prepare` with the rest, behind a key in the owner's
  switch file (`run-sandbox.json`: `"note_reads": "deny" | "off"`), which a run can't write.
  Off by default until the replay and a shadow period (§8) are clean.
- It applies only with the brokers on (1d): without a broker, `scoutctl kb` couldn't read, so the
  run keeps the 1c profile and health says why.
- **Self-test at launch**, after the broker answers (beside `python_starts`): under the final
  profile, `cat` of an existing note is refused while `stat` of it works; `scoutctl kb read` of it
  through the broker succeeds; with the exemption, `/bin/sh -c '<agent> --version'` is refused. A
  failure means the run keeps the 1c+1d profile and health says so, never an untested profile.
- Doctor and health show `note reads: denied (agent spared|no exemption)`.

## 6. What a run reads directly, and how the profile allows only those

The profile is default-allow (1c's design) with denies; §5.1 denies the note stores by name. What a
run legitimately reads directly in the vault, from the phases and the runner:

| Read | Why | After this change |
|---|---|---|
| its prompt and phase text | assembled by the runner outside the sandbox | unchanged (not in the vault's note trees) |
| `.scout-cache/session-context.json` and the runner's other caches | the run's map of tasks, KB dates, labels | readable |
| `.scout-cache/` scratch (outbound drafts, run notes) | its own scratch | readable |
| `action-items/*.md` (the daily files) | the action-items phase reads and edits them | readable; `action-items/context/` is a note tree |
| `.scout-logs/` | run health, its own logs | readable |
| `scripts/` | `scoutctl`, `git-safe-commit.sh` | readable (an interpreter reads a script to run it) |
| `CLAUDE.md`, `.claude/`, `docs/`, `scout-config.yaml` | the agent's and the engine's own configuration | readable |
| git metadata (HEAD, status, log) | finding its commits | through the broker (§7) |
| notes | through `scoutctl kb` | through the broker; the spared agent's own Read/Edit |

**Allow only those (later stage):** flip the vault to an allowlist for every process but the spared
agent: `(deny file-read-data (subpath <vault>))`, then allow back the rows above (and what the
replay finds). A folder the owner adds to the vault is then unreadable to a run's subprocesses until
listed, which fails closed. This is stronger than naming the note stores, but needs the replay to
build the list; §8 puts it after the denylist has run clean.

## 7. What breaks

By tool path (Claude Code runs, exemption on; the third column is without it):

| Tool path | With the agent spared | No exemption |
|---|---|---|
| Read of a note | works; labelled by the hook (needs §5.4's label verb) | refused → `scoutctl kb read` |
| Edit, MultiEdit, Write of an existing note | works | refused → `scoutctl kb edit`; Write of a new note works |
| Grep, Glob in the note trees | denied by the hook as today (the agent's embedded search runs as the agent) | refused by both |
| Bash direct reads (`cat`, `sed`, `rg`, `python`, …) | refused by the kernel (and by the parser first) | same |
| Bash writes in place (`>>`, heredoc `>`) | work | work |
| Bash `mv`, `rm`, `ln` of a note | refused → a broker verb (`kb move`/`kb delete`) or the owner | same |
| `scoutctl kb …` | works, through the broker | same |
| read-only git in the vault (`log`, `status`, `show`, `diff`, `grep`) | refused → `scoutctl kb delta` for history and diffs, a broker `git` verb for metadata (`rev-parse`, `status --porcelain`, `log --format` without patches) | same |
| `git-safe-commit.sh` | unchanged (1d broker) | same |
| hooks that read notes (`kb-read-label`, `front-page-reads`) | need the label verb (§5.4) | same |
| remote MCP connectors (Slack, Linear, …) | unaffected | same |
| a local stdio MCP server the owner configured | can't read notes (intended) | same |
| subagents (Task) | run in the agent's process: as Read/Edit | as Read/Edit |

By phase:

| Phase | Effect |
|---|---|
| run modes, run health (`00-run-modes`, `01-run-health`) | none: logs and caches |
| action items | daily files readable; context notes via `kb read`/Edit (spared) or `kb edit` |
| KB management, write protocol, meeting prep, inbox processing | reads already go through `kb`; edits as Edit (spared) or `kb edit`; the session-log row append as Edit or `kb edit` `append` |
| privacy, outbound (`check-outbound`) | through the broker |
| dreaming: deep work, fact-check | `kb delta --diff` through the broker in place of `git log`/`show` |
| research: knowledge integration | as KB management |
| research: Lab experiments | unchanged (the experiment already runs in the broker) |
| respond (Telegram) | `kb` reads through the broker; the send through the broker as today |
| engine change flow (`git-setup`) | unaffected (engine clones aren't in the vault) |
| commit, trailers | unchanged |

The phase text changes are: read-only git in the vault → `kb delta` and the git verb; with no
exemption, every note edit → `kb edit`. Each is a behavioural rule in `phases/`, so each gets an eval
seed (plugin `CLAUDE.md`).

## 8. Migration

1. **Broker `kb` verbs, client in `_kb_run`.** Works with today's profile (the broker can always
   read), so it ships first, changes nothing a run sees, and adds the run id to the audit line.
   Plus the `label` verb and the git metadata verb.
2. **Phase text:** read-only git in the vault → `kb delta` / the git verb. Eval seeds.
3. **Replay** the last 50 scheduled runs' tool calls through a model of the new rules
   (`scout.sandbox.replay` and `profile.decide`, extended with the read rules and "is this the agent
   process"), and list every call that would now be refused. Fix the phases until only intended
   refusals remain. Then the replay builds §6's allowlist.
4. **Shadow**: build the profile, self-test it, log what it would have refused (the replay on each
   finished run's transcript, or `(with report)` once its logging is confirmed), don't apply it. One
   week.
5. **Enforce for Claude Code runs**, agent spared, owner's switch on by default.
6. **Runtimes that can't be spared**: no-exemption profile once the phases edit with `kb edit` for
   them and `eval.sh kb-gate` holds.
7. **Optional, later:** the vault allowlist (§6); withdraw the exemption for Claude too if the
   kb-edit-only runs hold up.

**What the parser can then simplify (it stays, as the second layer and as the readable refusal):**
once step 5 is on for every runtime on a platform, a run's direct read that the parser misses is
refused by the kernel. So:

- the read classifiers (the command tables in `raw_read`, `program_reads`, `file_runners`,
  `ranked_walk`, `shell_shadows`, the variable/loop/substitution tracking in `live_run`, the
  script-file and interpreter readers) can be **frozen**: no new forms chased, a false deny fixed by
  narrowing, since a miss is no longer a leak; and their fail-closed defaults for forms they can't
  judge can relax to allow, which removes the false denies that cost runs work today;
- what they still do is say *why* in the transcript (`use scoutctl kb read`), which a bare
  `Operation not permitted` doesn't; keep the common forms for that;
- the `SCOUT_MODE`/`SCOUT_READER` rules matter less for reads (the broker's reader comes from the
  broker), but stay for the hooks that read them;
- unchanged: the write gate, the Read-label and Grep/Glob hooks (the spared agent's own reads), the
  outbound checks.

## 9. Linux

Linux has no run sandbox yet (`scout/sandbox/backend.py` registers only `darwin`; #946 is the
backend interface for one). The broker side (§5.4) is platform-neutral and carries over as is. The
profile side, by option:

- **Landlock** (kernel ≥ 5.13, unprivileged): rules are allowlists of hierarchies, and a process can
  only narrow its own and its children's rights. So "everything but the note trees" is written as
  allow-read on `/` minus the vault, plus each vault entry except the note trees, which is §6's
  allowlist by construction; a folder added later is unreadable (fails closed). Renames and links
  across hierarchies need `LANDLOCK_ACCESS_FS_REFER` (ABI 2, kernel ≥ 5.19). It restricts the
  launcher's whole process tree, the agent included: **no per-process exemption**, so §5.3 (all
  edits through `kb edit`) unless the agent itself applies Landlock to the commands it runs.
- **bubblewrap**: a mount namespace with an empty tmpfs over each note tree and over the vault's git
  dir; the broker runs outside it and sees the real vault. Also whole-tree, also no exemption, and
  needs unprivileged user namespaces (off on some distributions).
- **Claude Code's own Bash sandbox** (bubblewrap on Linux, `sandbox.enabled`) wraps only the
  commands the agent runs, not the agent: the shape of §5.2. If its filesystem settings can deny
  reads of the note trees, Claude Code runs on Linux get §5.2's effect without a Scout sandbox. To
  verify; on macOS it can't nest inside Scout's (1c's `conflict` status).

Recommendation: build Linux after its run write sandbox exists, with Landlock (no root, no
namespaces) and §5.3's no-exemption shape, or Claude Code's own sandbox for Claude runs if it
qualifies.

## 10. Residual risks and what stays with other layers

- **Other copies of note text** a run's processes could read: anything outside the denied trees that
  holds a note's text. The build lists every such store and denies it in the same rules (the note
  index is already denied, §1c); the replay (§8 step 3) and a scan of the engine's write paths
  for note text find them.
- **The spared agent's own reads** are as today: allowed, labelled, gated by the hooks.
- **The network**: a file sandbox can't see the vault's text elsewhere; out of scope.
- **Case and Unicode spellings**: SBPL matches paths case-insensitively here and the profile already
  writes every spelling `_forms` gives; the build adds a test of decomposed and composed spellings of
  a note's name.
- **The broker is new attack surface** with a larger request set than commit and push; the same
  mitigations as 1d (fixed verbs, JSON size caps, no argv or env from the request but the verb's own
  arguments, the broker's own reader and vault).

## 11. The prototype (branch `claude/sandbox-vault-read-denial-spike`)

Throwaway; not for merge.

- `plugin/engine/scout/sandbox/note_reads.py`: `rules()` and `with_rules()`, §5.1 rules 1–3 and §5.2's
  exemption, rendered as SBPL appended to the run's profile.
- `plugin/engine/scout/sandbox/broker.py`: verb `kb_read` (`Broker.kb_read`: the broker's reader,
  narrow-only `--reader`, `cmd_read`, the audit line, an uncut reply), `client_kb_read`,
  `kb_via_broker`.
- `plugin/engine/scout/cli.py`: `kb read` hands over to the broker in a sandboxed run with a broker.
- `plugin/engine/tests/integration/test_note_read_denial_kernel.py` (macOS): a scratch vault and HOME
  with made-up notes that exist and are committed, the 1c profile plus the rules, and a real
  `scoutctl broker serve`. It shows: `cat`, `head`, Python `open()`, a shell's in-process read,
  `grep -r`, `ls` and a read of the index are refused; `git cat-file` of a note is refused; a note
  can't be moved, its folder moved, linked, or the vault renamed; writes in place still work;
  `scoutctl kb read` of the same notes works through the broker, with the `[private]` label and
  `--json` visibility, `--lines`, and the audit line under the run's reader; `--reader owner` is
  refused and an `agent:` reader gets exit 3; with no broker the read fails with nothing shown; and
  with `/bin/bash` standing in for a spared agent, its own read works while its `cat`, a nested
  `bash` and Python are refused.

Results: see §11.1.

### 11.1 Test results

`tests/integration/test_note_read_denial_kernel.py` on macOS 26 (the build machine), under the shared build
lock: **16 passed** (44 s, most of it the broker's and the sandboxed Python's start). Every refused read
printed `Operation not permitted` and none of the made-up notes' text. Each `scoutctl kb read` through the
broker is one more Python start inside the sandbox plus one in-process read in the broker; the spike did
not measure it apart from today's in-sandbox `kb read`.

One test had to be fixed on its first run: a shell's in-process read (`x="$(<note)"`) was refused, but the
command still exited 0 because the `printf` after it ran. The test now chains it with `&&`. Nothing in the
design changed.

## 12. Decisions for Jordan

Answered on 2026-12-18, in #1089: **yes to all four recommendations.**

- **Q1. Spare the agent's process for Claude Code runs (§5.2)?** Recommended: yes. It keeps
  Read/Edit working, so no phase changes how it edits, and the kernel covers exactly the shell
  surface. The no-exemption shape (§5.3) stays for runtimes that can't be spared, and as a later
  option for Claude.
- **Q2. Deny reads of the vault's git dir in the first enforced stage?** Recommended: yes, with the
  git metadata verb and `kb delta` in place first (migration steps 1–2); otherwise history is a
  second way to every note.
- **Q3. Which folders are note stores?** The three trees and the index today. Recommended: also
  every folder the privacy policy marks private or local-only by path, read at launch, and later the
  vault allowlist (§6).
- **Q4. Default.** Recommended: off behind the owner's switch until the replay and a week of shadow
  are clean, then on.

## 13. Estimate for the real build

| Piece | Estimate |
|---|---|
| Broker `kb` verbs: client in `_kb_run`, verb allowlist, stdin, framed replies, worker, `label` verb, git metadata verb, tests | 5–6 days |
| Profile rules (§5.1), exemption and its launch checks (§5.2, §5.5), switch, doctor and health, model in `decide()` | 3–4 days |
| Hooks that read labels; phase text (git → `kb delta`/git verb) with eval seeds | 2–3 days |
| Replay of 50 runs through the new model, fixes; shadow week (calendar time) | 2–3 days + 1 week |
| Runtimes without the exemption: phase text for `kb edit`, `eval.sh kb-gate` | 4–5 days |
| Vault allowlist (§6), optional | 2 days |
| Linux (after its run sandbox exists): Landlock rules, tests | 1.5–2 weeks |

macOS, Claude Code runs (steps 1–5): about **3 weeks** of work plus the shadow week. Other runtimes:
about 1 more week. Linux: separate, after #946's Linux backend.
