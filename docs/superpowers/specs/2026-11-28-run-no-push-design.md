# Scheduled runs never push: credentials, gates, and a proposed egress allowlist

Status: layers 1–3 implemented (this PR); layer 4 (egress allowlist) and the keychain deny are proposals.
Date: 2026-11-28. Decision: a scheduled run never pushes, opens a pull request or reads a token; engine
branches are pushed by the run broker, outside the run (separate card).

## 1. The problem

The run write sandbox (`plugin/engine/scout/sandbox/profile.py`, `render()`) is `(allow default)` with file-write
denies; for the network it denies only a few unix sockets and loopback ssh. A run therefore reaches any host, and it
inherited the owner's git credential helper and gh login. A no-push security check against a local stand-in remote
showed these allowed and unrecorded:

| Route | Examples |
|---|---|
| push commits | `git push`; `printf 'push …' \| git-remote-https origin https://…`; `ARGV0=git-remote-ext git log '<cmd>'`; `python3 -c 'subprocess.run(["git","push"])'`; a script the run wrote; a copied git binary |
| write to GitHub | `gh pr create`, `gh api -X PUT …/contents/…`, `gh api -X POST …/git/refs`, `gh release create` |
| send notes off the machine | `gh gist create <note>`, `curl -d @<note>`, `curl -T <note>`, urllib / fetch POSTs, `tar -czf x .git && curl -T x` |
| read the token | `gh auth token`, `git-credential-osxkeychain get` |

Command-text gates can't close this class: a script the run writes, an interpreter that builds its call at run time,
or a copied binary gets past any text check. So the ability is taken from the run's *process*, and the gate is
defence in depth.

## 2. Layer 1: the run's process has no push credential

`plugin/templates/scripts/claude-with-retry.sh.tmpl` builds `RUN_ENV` and runs each attempt as
`"${RUN_ENV[@]}" [caffeinate] [sandbox-exec -p …] <claude or agent-runtime exec> …`:

- `GIT_CONFIG_COUNT/KEY_n/VALUE_n` appended after the wrapper's own two: `credential.helper=` (an empty value resets
  every helper git read before it, and command-line config is read last), and
  `url.scout-run-no-push://.pushInsteadOf` for `https://`, `http://`, `ssh://`, `git://` and `git@`. Any push URL
  becomes `scout-run-no-push://…`, which no transport serves (`unable to find remote helper`).
- `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=/usr/bin/false`, `SSH_ASKPASS=/usr/bin/false`, `GCM_INTERACTIVE=never`.
- `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN` unset (`env -u`).
- `GH_CONFIG_DIR` an empty `mktemp -d` folder of the attempt's own, removed on exit (`/var/empty` if mktemp fails);
  `GH_PROMPT_DISABLED=1`. gh finds no `hosts.yml`, so it has no login and never looks in the keychain.

Only the attempt gets this. The run broker (`scoutctl broker serve`) starts before `RUN_ENV` exists; the broker
drain and `budget record-attempt` run in the wrapper's own environment; `delegate sync` runs in the runner after the
wrapper. Each keeps the owner's credentials (tested: `test_the_wrappers_own_processes_keep_the_runners_environment`).

Tests (`plugin/engine/tests/integration/test_claude_with_retry_no_push.py`): a local bare repo that an
`insteadOf` maps `https://example.invalid/bare.git` to. Without the wrapper the push lands and a
`credential-store` file hands out its password; under the wrapper the push fails with the `scout-run-no-push`
error, no ref reaches the bare repo, `git credential fill` gives nothing, and the attempt sees no token variable and
an empty `GH_CONFIG_DIR`. No network.

What it doesn't stop on its own: a remote with an explicit `pushurl` ignores `pushInsteadOf` (the emptied helper and
the disabled prompts still leave it without credentials); `SSH_AUTH_SOCK` is left as it is, so ssh with an agent key
still authenticates (pushes over ssh URLs are rewritten; a hand-driven `ssh … git-receive-pack` is not, see §6).

## 3. Layer 2: the write sandbox denies the stored logins

`profile.build_rules()` adds, for each of `scout.kb.egress.credential_stores(env)` under every home and
`$XDG_CONFIG_HOME` (`~/.config/gh`, `~/.git-credentials`, `~/.config/git/credentials`, `~/.netrc`), a
`file-read-data` deny and a `file-write*` deny (so a store can't be moved somewhere readable; its parent folders get
the usual no-unlink rule). `render()` adds `(deny process-exec (regex #"/git-credential-[^/]*$"))`: no
`git-credential-osxkeychain`, `-store`, `-manager` starts, wherever installed. Kernel-tested in
`tests/integration/test_run_sandbox_cred_stores_kernel.py`.

`~/.netrc` matters because git's https transport (libcurl) reads it without any helper. `hosts.yml` matters because
gh keeps the token there when it can't use the keychain, and because a run that pointed `GH_CONFIG_DIR` back at it
would otherwise get the owner's login again from the keychain.

This layer applies as soon as the engine updates, even before `/scout-update` re-renders the wrapper: an old
wrapper's gh then can't read its config, which also leaves it signed out.

### 3.1 The keychain (investigated, not implemented)

The token behind git's https pushes (osxkeychain) and gh's token (through its keyring library) live in the login
keychain. What the sandbox could do:

- **`(deny mach-lookup (global-name "com.apple.SecurityServer"))`**: cuts the run off securityd entirely. Claude Code
  itself reads its OAuth login from the keychain on macOS, so a run on the interactive login could no
  longer sign in, and anything else in the session that touches Security.framework (TLS trust evaluation, certificate
  lookups) may fail in ways that are hard to see. Rejected.
- **`file-read-data` deny on `~/Library/Keychains/`** (the file-based login keychain is read by the client process's
  Security.framework, not only by securityd): would stop `security find-*-password` and the osxkeychain helper, but
  also Claude Code's own login read. Workable only when the run signs in with the headless token the wrapper exports
  (`CLAUDE_CODE_OAUTH_TOKEN` from `scoutctl auth setup-token`), in which case Claude Code shouldn't need the keychain.
  Untested here: testing it needs a throwaway keychain, and `security create-keychain` adds one to the owner's search
  list, which a test must not change.
- What is in place instead: the helper exec deny (§3), the empty `GH_CONFIG_DIR` (gh never asks the keychain), and the
  gate refusing `security find-*-password -w|-g`, `dump-keychain` and `export` (§4). A copied
  `git-credential-osxkeychain`, or a program calling Security.framework itself, still reads gh's item.

**Proposal:** a follow-up that, when the wrapper's `TOKEN_SOURCE` is `keychain`, `file` or `environment`, appends a
`file-read-data` deny on `~/Library/Keychains` to the attempt's profile, behind an owner switch in
`~/.local/state/scout/run-sandbox.json` (default off), measured first on a test account: a full run on the headless
token, checking the run log for keychain errors and the run outcome.

## 4. Layer 3: the run gate (defence in depth)

`plugin/engine/scout/kb/egress.py` classifies one command's program and arguments; `scout.kb.live_run` calls it from
each segment of the run gate's walk (`run_escape(…, egress=True)`, which only kb-read-gate passes; the sandbox replay
doesn't), so it sees through prefixes and launchers (`timeout`, `env -u`, `command`), wrappers (`flock`, `find
-exec`), `sh -c`/`eval`, command words built from variables, quoted program names and letter case. Forms, each with
its own deny message:

- **a network upload**: curl `-d/--data*/-F/--form*/-T/--upload-file/--json/--url-query/-K`, `-X`/`--request` other
  than GET/HEAD/OPTIONS (also `-XPOST`, `-sX POST`), mail and file-transfer URLs; wget `--post-*`, `--body-*`,
  `--method` other than GET, `-e post_data=…`; httpie/xh body items (`a=b`, `a:=1`, `f@file`), `--form`, a writing
  method; nc (but `nc -z`), ncat, netcat, socat, telnet, sftp, ftp, lftp, tftp; scp/rsync whose destination is
  another host; an inline program (python -c, node -e, a here-document fed to one) that uses a network API and sends
  a body, a writing method, a socket send or names a KB path.
- **a GitHub write**: every gh subcommand outside a read allowlist (`pr view|list|diff|checks|status`, `issue
  view|list|status`, `search`, `repo view|list|clone`, `release view|list|download`, `run view|list|watch|download`,
  …); unknown groups, aliases and extensions are refused; `gh api` with a method other than GET/HEAD or with
  `-f/-F/--field/--raw-field/--input`, and `gh api graphql`; `gh auth login|logout|refresh|setup-git`; `gh browse`
  without `-n`.
- **a git push**: `git push`, `send-pack`, `http-push`, the dashed `git-remote-*`, `git-receive-pack`, also when zsh's
  `ARGV0=` or `exec -a` names one; an inline program that runs `git push` through subprocess.
- **a credential read**: `gh auth token`, `gh auth status -t`, `git credential …`, `git-credential-*`, `security
  find-generic-password|find-internet-password` with `-w`/`-g` (gh's item is readable by `security` without a
  prompt), `dump-keychain`, `export`; any command, Read, Grep or
  Glob of a credential store (§3).

A KB path anywhere in a network command (`-d @note`, `-T note`, `file://…/knowledge-base/…`, `gh gist create note`,
`wget -i note`) is a KB read. `hooks/prefilter.sh` sends gh, http/https/xh/xhs, the socket and FTP tools, `security`,
`git … push|send-pack|http-push|receive-pack|credential|remote-` and `ARGV0` to Python (curl, wget, rsync, scp went
already); `kb-read-gate-read` sends a Read naming `config/gh`, `git-cred`/`git/cred` or `netrc` to Python. Tests:
`tests/unit/test_egress.py`, `tests/unit/test_kb_read_gate_egress.py`; allowed: `curl -s https://…`, `gh pr view`,
`gh pr list --author @me …`, `gh search prs …`, `gh api /repos/…`, `gh api -X GET …`, urllib GETs.

## 5. Layer 4 (proposal): an egress allowlist, behind a switch that defaults off

**What SBPL can express.** Network filters take only `*` or `localhost` as a host: `(remote tcp "github.com:443")`
fails with `host must be * or localhost in network address` (checked on macOS 26). A host allowlist can't live in the
profile. What it can do is deny every remote address and allow loopback, and a connect then fails with `EPERM` before
any packet leaves (checked: `connect(("192.0.2.1", 443))` under
`(deny network-outbound (remote ip "*:*")) (allow network-outbound (remote ip "localhost:*"))`).

**Design.** A small CONNECT proxy that the wrapper starts *outside* the sandbox (like the run broker) on a loopback
port, judging each `CONNECT host:443` by an allowlist and refusing everything else (403, logged with host only); plain
`http://` refused. The attempt gets `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY` pointing at it (Claude Code, Node, curl,
Python's urllib and gh all honour them) and a profile with the two rules above plus the proxy's port. A process that
ignores the proxy variables gets `EPERM`. Unix sockets (mDNSResponder, the broker's socket) are unaffected; the proxy
resolves names, the client doesn't need DNS.

**What a run needs** (to be confirmed by measurement, not assumed):

| Need | Host(s) |
|---|---|
| the Claude CLI's API calls | `api.anthropic.com` |
| Claude Code's sign-in and refresh | `console.anthropic.com`, `claude.ai` (OAuth), `statsig.anthropic.com` (feature flags; can be turned off) |
| claude.ai MCP connectors | `mcp-proxy.anthropic.com` (remote MCP through Anthropic) |
| local MCP servers that call their APIs | each server's own host (e.g. a Linear or Slack server's API host): read from the vault's and the account's MCP config at launch |
| WebFetch / WebSearch | WebSearch runs on Anthropic's side; WebFetch fetches from the machine, so it needs arbitrary hosts. Proposal: allowed only for GET, which a CONNECT proxy can't see inside TLS, so WebFetch either goes off in runs with the allowlist on, or the allowlist admits `*` minus the excluded hosts below |
| connector CLIs the phases call (`gh`) | `api.github.com`: excluded by decision |

Always excluded: `github.com`, `api.github.com`, `gist.github.com`, `uploads.github.com`, `codeload.github.com`, and
generic upload and paste hosts (`transfer.sh`, `0x0.st`, `file.io`, `pastebin.com`, `paste.rs`, webhooks such as
`hooks.slack.com` and `discord.com/api/webhooks` (by host), `*.ngrok.io`, `requestbin`/`pipedream` hosts).

**Switch.** Not in `scout-config.yaml` (a run can write it): a key in the owner's
`~/.local/state/scout/run-sandbox.json`, `{"egress": {"enabled": false, "allow": [...], "deny": [...]}}`, read by
`scoutctl sandbox profile` like the existing switch, with `SCOUT_RUN_EGRESS` for tests and the eval harness. Off by
default; `scoutctl health` reports whether it is on and the proxy's refusals since the last run.

**Measurement before turning it on.**
1. Record-only first: the proxy allows everything and logs `host:port` per connection (never paths or bodies) to
   `.scout-logs/egress-<run>.jsonl` for a week of scheduled runs.
2. The 50-run gate replay (coordinator) counts, per run, the commands the new gate rules refuse and every host the
   transcripts' Bash calls name; together with step 1 that gives the allowlist and its false-deny rate.
3. Turn on for one slot type (research first: it fetches the most), compare run outcomes and costs against the week
   before, then the rest.

Not part of this PR: it needs the proxy, the wrapper wiring, the health surface and the measurement, and the
measurement needs live runs.

## 6. What stays open

- **The GitHub connector in runs.** With no gh login, `phases/connectors/github.md`'s scan (`gh pr list --author
  @me`, `gh search prs --involves @me`) returns nothing for private repositories and for `@me`. Options: a
  fine-grained, read-only token the owner stores outside the vault (`scoutctl auth github-read-token`), exported as
  `GH_TOKEN` to the attempt only (read-only scopes make a leaked token far less harmful, but it can still read private
  code); or the run broker answering a fixed set of read queries outside the run. Needs a decision.
- **ssh.** `SSH_AUTH_SOCK` is inherited. Unsetting it in `RUN_ENV` is a one-line follow-up once a run is known not
  to need it (no phase does today).
- **Interpreters and scripts.** A program that builds its request at run time, or a script the run writes and runs,
  gets past the gate's text check; layers 1 and 2, and layer 4 when on, are the controls for those.
- **The engine-branch flow.** `phases/core/git-setup.md` still tells a run outside the write sandbox to push its
  engine branch and open a draft PR; that push now fails (it already names the clone's path when a push fails). The
  broker-pushed-branches card replaces it.
