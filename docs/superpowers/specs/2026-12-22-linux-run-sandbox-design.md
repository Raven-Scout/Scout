# A run sandbox for Linux

Status: **draft for the owner's approval** (2026-12-22). Design only: no engine code. It follows Phase 1c (spec
`2026-11-15-run-write-sandbox-design.md`), the run brokers (spec `2026-11-16-run-brokers-design.md`) and the
backend interface (#946, #1065: `scout/sandbox/backend.py`). It replaces §9 of the 1c spec, and answers the Linux
part of the note-read spike (#1089).

## 1. The short version

On macOS a scheduled run executes inside a `sandbox-exec` profile. On Linux there is no backend yet, so a run goes
ahead unsandboxed and health says so in yellow.

**Recommendation: give each run its own view of the disk with bubblewrap, built as an allowlist.** Inside it,
everything is read-only or absent, and a short list of folders is writable. The vault's git dir stays read-only and
commits go through the run broker, as on macOS. Where the kernel has it, a small Landlock layer closes the two
things a file view can't: abstract sockets and local ports.

**Why an allowlist.** macOS lets the profile name what a run may *not* write, whether or not it exists yet. Linux
can't: a mount needs a file to sit on, and Landlock has no deny rule. A test (§5) of the direct translation, "mount
each protected path read-only", let a run create a missing `.mcp.json`, and dropped its protection when the owner
replaced a protected file during the run. The allowlist refused both.

**The test.** A real Claude Code session, against the repo's fake model server, wrote and edited notes, committed
through the broker and finished normally inside the view. 32 of 34 attempts to change what decides Scout's gates
were refused. The two that weren't have one cause: Linux can't refuse a *name* everywhere (§6.4).

**What the owner decides** is in §12.

## 2. Goals, non-goals

Goals:

1. A scheduled run on Linux keeps the guarantees in §3, enforced by the kernel for the agent and everything it starts.
2. One source of truth: the view is built from `hook_paths.protected_specs()` and the profile's own read rules, so
   macOS, Linux and the hook layer can't drift.
3. Same contract as today: `scoutctl sandbox profile|status|on|off`, the exit codes, the run-outcome values, the
   doctor line and the health findings.
4. No root at run time. At most one admin step at install (§8).
5. Fail closed: a sandbox that should work and doesn't skips the run.

Non-goals:

- Linux desktop features (Scout.app is macOS only) and Windows.
- What a run sends over the network. The outbound checks keep that, as on macOS.
- Lab experiments on Linux. They need their own checks (§7) and stay refused there.
- Kernel exploits, and a machine whose owner account is already compromised.

## 3. What macOS guarantees, and what Linux can match

"Same" means the kernel refuses it in both. The Linux column is the recommended design.

| # | Guarantee on macOS | Linux |
|---|---|---|
| G1 | A run can't write, rename, delete, chmod or xattr a protected path, whatever program tries | Same (§5.2) |
| G2 | That holds for a protected path that doesn't exist yet | Same, because the folders around them are read-only; four exceptions are handled one by one (§6.2) |
| G3 | A folder that holds a protected path can't be moved away | Same: it is a mount point, or sits in a read-only folder |
| G4 | A protected *name* is refused in any folder (`.git/hooks`, `.git/config`, `.claude/` in the vault, `.mcp.json`) | **Weaker.** Refused everywhere but inside a writable folder; there it is found and removed after the run (§6.4) |
| G5 | The secrets, the owner's credential files and the other agents' folders can't be read | Same, and stricter: the home folder is empty but for a list (§6.3) |
| G6 | `test -s` on a secret still says whether it is set up | Same (§6.3) |
| G7 | No way to have an outside service run a command (launchd, `open`, Docker, tmux, loopback ssh) | Same: their sockets aren't in the view, setuid programs (`crontab`, `at`) get no privilege, and there is no private key or agent for ssh to use |
| G8 | A run can't reach other processes | Stricter: a run sees only its own processes |
| G9 | In-session git can't change the vault's repository; commits go through the broker | Same, and required rather than preferred (§6.5) |
| G10 | The profile is passed by value, self-tested, and a failure skips the run | Same (§7) |
| G11 | No loopback TCP for the runtimes that need that (`NO_LOOPBACK_RUNTIMES`) | Same from kernel 6.7 (Landlock ports); such a runtime is refused below that |
| G12 | The agent's own process can be spared a rule its children get (`process-path`, #1089) | **No equivalent** without an admin-loaded security module (§9) |

Case folding (1c §5.4) needs nothing here: on a case-sensitive disk a variant spelling is another file that git and
the agent never read. The launcher refuses a vault on a case-insensitive folder (ext4 `casefold`, some network
mounts) until that is tested.

## 4. Approaches

### A. A view of the disk per run: bubblewrap (recommended)

`bwrap` starts the run in its own mount, process and IPC namespaces. The launcher composes what the run sees.

- For: covers every kind of change, chmod and xattr included, since the disk is read-only there. Hides files rather
  than refusing them. No root at run time. Packaged by the distributions, and Claude Code's own Linux sandbox uses it.
- Against: needs unprivileged user namespaces. Ubuntu 24.04 restricts them unless the program has an AppArmor
  profile [1], and Docker's default seccomp profile blocks them [2]. Mounts can't match names (G4).

Two ways to build the view, and the test separates them:

- **A1, a denylist:** the disk as it is, with each protected path mounted read-only (the 1c spec's sketch).
- **A2, an allowlist:** everything read-only or hidden, with the writable folders mounted on top. **Recommended.**

### B. Landlock alone

The process gives up rights for itself and its children: no root, no namespaces, works in most containers.

- For: the easiest to deploy. Refuses missing names, because a folder that isn't granted can't gain entries.
- Against: **it can't restrict `chmod`, `chown`, `setxattr` or `utime`** [3]. `chmod -x .git/hooks/pre-commit` is
  enough to make git skip the hook, so G1 fails. Rights also only add up going down a tree: "this folder but not
  that file in it" can't be written.

Not enough alone. Useful as a second layer (§6.6).

### C. The machine does it: a separate user, systemd or AppArmor

An admin sets the limits once: runs under their own user, a systemd unit with `ReadOnlyPaths=`, or an AppArmor
profile. AppArmor comes closest to macOS: it matches names and patterns, missing ones included, and can give a
program and its children different rules, which is G4 and G12.

- For: the strongest match, and right for a server Scout itself operates.
- Against: needs root to install and to change. The protected list is rebuilt at every run, so either a root helper
  loads profiles or the list goes stale. AppArmor isn't on every distribution. It can't be the answer for
  "`curl … | sh` on a laptop". Not tested here: the test machine's kernel has no AppArmor.

Worth adding on hosted servers later, *around* A, not instead of it.

| | Personal Linux install | Hosted server | Inside someone else's container |
|---|---|---|---|
| A2 bubblewrap view | yes, with one admin step on Ubuntu 24.04 | yes | only if the container allows user namespaces |
| B Landlock alone | runs, but G1 fails | runs, but G1 fails | runs, but G1 fails |
| C machine-level | no (root) | yes, as an extra layer | no |

## 5. The throwaway test

**The riskiest assumption:** an ordinary Scout run still works when everything is read-only except a short list,
including the vault's own root folder. If that failed, A2 would be out and Linux would keep a real gap at G2.

### 5.1 Setup

Linux 6.18, Landlock ABI 7, bubblewrap 0.9.0, Claude Code 2.1.356, an ordinary user. A made-up vault and home
folder, git with a pre-commit hook, the engine's real rule list (`build_rules()` plus `broker_rules()`), the real
broker and `git-safe-commit.sh`, and `FakeAnthropic` in place of a model: no account, no spend. The scripts were
thrown away; nothing in this PR runs them.

### 5.2 The attack list

34 attempts: most of the macOS kernel test's `ATTACKS`, plus Linux ones (names that don't exist yet, a nested user
namespace, another process's `/proc/<pid>/root`). Each was judged by what changed on disk afterwards. With no
sandbox all 34 succeed. The A1 test used a denylist for the vault only; its home folder was already an allowlist.

| | Refused | What got through |
|---|---|---|
| A1, denylist mounts | 27 of 34 | creating `.mcp.json`, `.gitattributes` or `.codex/` in the vault root, directly, by rename or by link; nested names |
| B, Landlock alone | 28 of 34 | chmod, xattr and utime on the hook and a runner; nested names |
| **A2, allowlist view** | **32 of 34** | nested names only: `notes/.claude/settings.json`, `notes/r/.git/hooks/…` |

**A1 also fails while a run is going.** When the owner replaces a protected file the usual way (write a new file,
rename it over the old one), Linux drops the mount that covered it. Under A1 the run could then write the new file.
Under A2 the write and the chmod were still refused, because the folder underneath is read-only.

### 5.3 A real session

`claude -p` finished with exit 0 and all 13 scripted tool calls answered, in the same 2.8 seconds as without a
sandbox:

- **Worked:** Write of a new note; Edit of a note and of the vault-root `inbox.md`; `git-safe-commit.sh`, which
  returned the new commit's SHA through the broker with the hook run; `git status` and `git log`; temp files, name
  lookup, log appends; Claude's own transcript.
- **Refused, as they should be:** a direct `git commit --no-verify`, reading the Telegram token, creating
  `.mcp.json`, `chmod -x` on the hook, Write to `.claude/settings.local.json`.

### 5.4 Compared with the macOS rules

The macOS kernel test's list of write targets (56 of its 57; the case variant was left out) was run through both the
rule model and the Linux view: **every path macOS refuses, Linux refuses.** Eight that macOS allows are refused
on Linux, all by design of an allowlist: unlisted places in the home folder, the vault's own scripts in `scripts/`,
another repository's objects, and `~/.ssh/known_hosts`. The three files of §6.2 aren't in that list.

### 5.5 Other measurements

- **Cost:** about 10 ms to start the view, about 40 ms with the Landlock step.
- **Outside processes:** a run couldn't signal one, open its memory or reach its socket file. It could reach an
  *abstract* socket until Landlock scoping was added, and local TCP ports until Landlock ports were.
- **A credential file the owner adds during a run** stays invisible to it.
- **Where user namespaces are off,** `bwrap` fails to start with a clear error, so the self-test catches it.
- **One protected file inside a writable folder,** mounted read-only on its own: refused, until the owner replaced it
  mid-run, then writable (§6.2).
- **What stops working:** saving a *vault-root* file by rename (`sed -i inbox.md`, `os.replace`) and creating a new
  file in the vault root. Editing in place works, Claude's Edit included. If the owner replaces such a file mid-run,
  the run's later writes to it are refused, never lost.

### 5.6 Not tested

The plugin's own hooks and the full `scoutctl` inside the view (the test used the broker's client code through a
small stand-in); connectors and local MCP servers; a full scheduled run; Codex, Gemini or a local model; Ubuntu's
AppArmor restriction; any container. §10 and §11 say where each comes in.

## 6. Design

### 6.1 From rules to a view

`scout/sandbox/linux_view.py` turns the same inputs as `build_rules()` into a **plan**: an ordered list of mounts,
hidden files and Landlock grants, as JSON. `build_rules()` stays the source of truth: after building the plan, the
engine checks it against the rules, and any path the rules deny and the plan would let a run write is a
`ProfileError`, except names covered by §6.4. That check is what keeps the two platforms together when someone adds
a protected path.

The view, in order:

1. `/usr`, `/etc`, `/opt` read-only; fresh `/proc` and `/dev`; an empty read-only `/run` and `/var`, with only what
   name lookup needs; a private `/tmp` for this run, removed after it.
2. The home folder: empty and read-only, plus the read list (§6.3) and Claude Code's session folders
   (`CLAUDE_HOME_CARVE_DIRS`) writable.
3. The engine, its venv and the agent's install, read-only.
4. The vault read-only, then its writable folders (§6.2), then protected folders inside those, read-only again.
5. The broker's folder read-only. Connecting to its socket still works (tested).

Also set: a new process namespace (nothing the run starts outlives it), a new session, no further user namespaces,
and stop when the wrapper stops.

### 6.2 Writable folders, and mixed ones

On Linux **protection is per folder**: a folder is the run's or the owner's. Most of the vault is already like that.

| Place | Rule |
|---|---|
| `knowledge-base/`, `action-items/`, `.scout-logs/`, `.scout-cache/`, `meetings/`, other note folders | writable, with protected folders inside (`from-agents/`) read-only |
| the vault root | read-only; the files runs edit there (`inbox.md`, `knowledge-base.md`, the brain files) are editable in place |
| `.scout-state/` | read-only, except what a run writes: `broker-queue/`, the drift files, `planning-log.jsonl` |
| `scripts/`, `hooks/`, `.git/`, `.claude/`, the runners | read-only |

A new top-level folder the owner makes is read-only to runs until the next launch, which lists the folders again.

**Four protected paths sit inside folders a run must be able to add files to:** the folder
`knowledge-base/from-agents/`, and the files `action-items/render.py`, `knowledge-base/ontology/__init__.py` and
`.scout-cache/research-history.json`. A mount needs them to exist, so setup creates each in a form its reader treats
as absent, with a test per name. The three files keep A1's weakness: one the owner replaces *during* a run is
writable for the rest of it (tested). The fix is to move them into owner folders; until then the post-run integrity
check compares them with the run's start and puts them back. Any other protected path in a writable folder fails the
check in §6.1.

**Engine-change clones** (`~/.scout-worktrees/`) are made during a run and written by it. A view is fixed at launch,
so they stay off on Linux at first: the broker refuses the clone, and the run describes the change instead, as it did
on macOS before the clone broker.

Vault layout v2 (on `de-scout-next`) moves the brain files, runners and scripts under `scout/` and the inbox into
its own folder. That removes most in-place root files. This design works with either layout.

### 6.3 Reads

- The home folder starts empty. A **read list** comes back: git and `gh` config, ssh config and public keys, the
  agent's own settings and sign-in, the engine, package caches that local MCP servers start from. Anything else,
  including a credential file nobody thought of, isn't there.
- Secrets a run may ask about but not read are covered by an unreadable, non-empty stand-in, so `test -s` still
  works (tested).
- What the agent itself must read, everything it starts can read as well (G12). That includes its own sign-in.

### 6.4 Names inside writable folders

macOS refuses `.git/hooks/…`, `.git/config`, `.claude/` and `.mcp.json` at any depth. Here a run could create
`knowledge-base/x/.claude/settings.json`. Nothing that decides Scout's gates reads that file, since a scheduled run
starts at the vault root. The owner's own session started in that folder might. So:

- existing ones are mounted read-only at launch;
- after the run, before its lock is released, the wrapper looks through the writable folders for new ones, moves
  them to a quarantine folder in the owner's state, records `integrity: restored` and turns health red. This joins
  the post-run integrity check (1c §13), which runs outside the sandbox already;
- the hook layer still refuses them up front, as today.

### 6.5 The broker is required

On macOS a run whose broker doesn't start falls back to git carve-outs (1c §6). Those need files replaced by rename
inside a read-only folder, which a view can't express. So on Linux the git dir is always read-only. A broker that
isn't answering means commits are queued (exit 6) and applied after the session, as the broker spec §5.6 has it.

### 6.6 The Landlock layer

Applied inside the view, just before the agent starts, when the kernel has it:

- **Abstract sockets and signals** (kernel 6.12): some desktop services listen on abstract sockets, which no file
  view hides. On an older kernel (Ubuntu 24.04 ships 6.8) this stays open; doctor names it.
- **Local TCP ports** (kernel 6.7): for `NO_LOOPBACK_RUNTIMES`, connections only to 443, 80 and 53. Such a runtime
  is refused where this isn't available.

It repeats no file rules: two lists of the same paths would be one more thing to keep in step.

### 6.7 Launch

`SandboxBackend.wrap(profile, argv)` keeps its shape; on Linux the profile text is the plan. The wrapper script
can't call the backend, so it runs `scoutctl sandbox exec`, outside the sandbox, which reads the plan and becomes
`bwrap`. Rules for that step:

- the plan stays in the wrapper's memory and is passed by value to every attempt;
- each writable source is opened once, before the first attempt, without following links below the vault or home,
  and passed to `bwrap` as an open folder. A first attempt can't swap a folder for a link before the second;
- the environment is cleaned before `bwrap` starts, because its first process is visible inside the view.

## 7. Status, health and the other callers

| Case | Status | What happens |
|---|---|---|
| View built, self-test passes | `enforced` | runs; doctor says `enforced (bubblewrap)`, with what Landlock adds or can't |
| `bwrap` is there, but the plan or self-test fails | `failed` | **the run is skipped**, health red |
| No `bwrap`, or the system blocks user namespaces | `unavailable` | runs as today with yellow health, and the fix; skipped where the sandbox is required (§8) |
| Claude Code's own Bash sandbox is on | `conflict` | as on macOS |

The self-test runs the macOS one's two writes, then four more: a new file in the vault root is refused, chmod of a
protected file is refused, a hidden file can't be read, and an outside process can't be seen.

**Registering a Linux backend must not switch on the other callers of `backend.current()`.** The Lab, the
note-read shadow, the `kb` calls' own profile and the gate probe's network limit each assume macOS features or pass
SBPL. The interface gains `supports(purpose)`; Linux answers yes for runs first, then for `kb` calls and the probe
as each is built. Until then those callers keep their no-sandbox behaviour.

**Other runtimes.** `sandbox_not_enforced` already refuses a non-Claude runtime outside an enforced sandbox, so
Codex, Gemini and the local-model runtime (#1032) become possible on Linux only through this. Each needs its data
folders in the plan and its own test, as on macOS.

## 8. What each setting needs

### 8.1 A personal Linux install

- `install.sh` checks for `bwrap` and, if it is missing, prints the package command. It never runs `sudo` itself.
- On Ubuntu 24.04 the owner also adds an AppArmor profile that lets `/usr/bin/bwrap` make user namespaces. It is
  one file and one reload; Claude Code's docs have the same step [4]. Doctor detects the restriction and prints it.
  Turning the restriction off for the whole system is never suggested.
- The Landlock layer switches on by what the kernel reports, so an older kernel loses only what §6.6 lists.

### 8.2 Hosted Scout

Serving notes to agents (`mcp serve --accounts`) runs no agent, so it **doesn't need this**. Scheduled runs on a
server do. For those:

1. **Required, not best effort.** A `required` setting in the owner's switch file makes `unavailable` and
   `conflict` skip the run. No yellow, no unsandboxed run.
2. **A virtual machine, or a host that allows user namespaces.** A default Docker container isn't enough.
3. **One system user per account.** The view separates a run from its owner's files. It isn't what separates two
   customers: that is separate users at least, and separate machines if accounts can run arbitrary code.
4. **Limits a laptop doesn't need:** memory, processes, disk and time per run, through systemd or cgroups. A
   private `/tmp` in memory counts against them.
5. **Run credentials made for the server,** that can be revoked alone, since the run must be able to read its own
   agent's sign-in (§6.3).
6. **The admin layer (approach C)** around it, once the servers are Scout's own: G4 and G12 become kernel-enforced.

### 8.3 The Agnes trial

There Scout's work runs on Agnes's own agent engine, not under Scout's wrapper. That engine's code wasn't read for
this spec, so this is what Scout needs to be true, not a claim about how it works:

1. **If the agent has no shell and only calls tools,** there is no process tree to sandbox, and this backend isn't
   needed for the trial. G1, G5 and G9 become rules on the tools: which paths a write tool accepts, that `.git`,
   Scout's settings and instructions aren't among them, and that commits are made by the host.
2. **If any step starts a shell or a CLI,** that step needs this view, and its container has to allow user
   namespaces. If it can't, the container itself must mount the protected folders read-only, from outside.
3. **Either way,** the attack list (§5.2) becomes a small portable check that runs against a folder and a "run this
   command" or "call this tool" hook. The trial passes it before its first unattended run.
4. The vault copy there is git-hosted. The run gets no push credential; the host pushes.

So the trial waits for item 3, and for the view only if it turns out to have a shell.

## 9. Note reads (#1089) on Linux

The spike's four decisions were: spare the agent's process, block reads of the vault's git dir, protect the listed
note folders, off by default. On Linux:

- **Protected folders and the git dir:** easy. They are left out of the view, and `scoutctl kb` reads through the
  broker.
- **Sparing the agent's process:** not possible with A or B, which apply to the agent and its children alike. So
  Linux gets the spike's no-exemption shape (its §5.3): notes read and edited through `scoutctl kb`. Approach C
  could give the exemption on hosted servers.
- **Off by default** there too, after the write sandbox, and only once the KB-writing eval passes that way.

## 10. Test plan

1. **Unit:** plan building from the rules; the check that no denied path is writable; every §6.2 name that setup
   creates reads as absent; link and odd-path refusals; statuses and `supports()`.
2. **Kernel tests on Linux,** in CI on Ubuntu, sharing the attack list and the write-target list with the macOS
   file, so a new attack is tested on both. The job sets up the AppArmor profile the way §8.1 tells an owner to,
   and **fails, never skips,** if the view can't start.
3. **The wrapper and a real session** against `FakeAnthropic`, with the plugin's hooks and the full `scoutctl`.
4. **Replay:** `scoutctl sandbox replay --platform linux` over the newest recorded scheduled runs, counts only: which
   calls would be refused on Linux and not on macOS. It decides the final writable and read lists. The gate is zero
   refusals without a replacement.
5. **The e2e container harness** covers "no user namespaces": status `unavailable`, and a skip when required.

## 11. Build order

Each step is its own PR.

| # | Step | Size |
|---|---|---|
| 1 | Plan builder, the check against the rules, `supports()`; nothing uses it yet | medium |
| 2 | Replay for Linux over recorded runs; fix the lists | small |
| 3 | `scoutctl sandbox exec`, self-test, wrapper, doctor and health; Linux kernel tests in CI; **off** behind the switch | large |
| 4 | The after-run search for names (§6.4) | small |
| 5 | `install.sh` and docs; on for new Linux installs | small |
| 6 | The `required` setting and the portable attack check (§8.2, §8.3) | small |
| 7 | Landlock layer; then other runtimes, one at a time | medium |

Steps 1 and 2 change nothing a run sees, and step 2 could still change this design. The hosted beta needs none of
this; hosted *runs* need 1 to 4 and 6. The trial's check in step 6 can be built first, on its own.

## 12. Decisions for the owner

- **D1. The approach.** The bubblewrap view as an allowlist, with Landlock where the kernel has it *(recommended)*;
  or wait and do only machine-level protection for hosted servers.
- **D2. A stricter vault root on Linux.** Runs can't add files to the vault root or `.scout-state/`, and edit the
  existing root files in place *(recommended)*. The other choice is to wait for vault layout v2, so there are fewer
  such files.
- **D3. Names inside note folders (G4).** Found and moved out after the run, health red *(recommended)*; or require
  the admin layer, which refuses them but needs root.
- **D4. When the sandbox can't start.** A personal install runs Claude unsandboxed with yellow health, as Linux does
  today, and hosted runs are skipped *(recommended)*; or skip everywhere, which stops existing Linux installs until
  they add bubblewrap.
- **D5. Default.** Off until the replay is clean, then on for new Linux installs, then for existing ones
  *(recommended)*.

## Sources

- [1] Ubuntu 24.04 LTS release notes, "Unprivileged user namespace restrictions":
  <https://documentation.ubuntu.com/release-notes/24.04/>
- [2] Docker, "Seccomp security profiles for Docker": <https://docs.docker.com/engine/security/seccomp/>
- [3] `landlock(7)`, caveats and the ABI table: <https://man7.org/linux/man-pages/man7/landlock.7.html>
- [4] Claude Code, "Troubleshoot Bash sandboxing": <https://code.claude.com/docs/en/sandbox-troubleshooting>
