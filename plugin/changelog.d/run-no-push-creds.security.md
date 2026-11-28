- **A scheduled run can't push, write to GitHub, upload a file or read a token** (2026-11-28). Before this, the
  write sandbox allowed outbound connections and a run inherited the owner's git credential helper and gh login,
  so a run could push commits (`git push`, `git-remote-https` directly, a script it wrote), open pull requests
  or write files (`gh pr create`, `gh api -X PUT …/contents/…`), send notes off the machine (`gh gist create`,
  `curl -d @…`, `curl -T`) or print the token (`gh auth token`, `git credential-osxkeychain get`), and no gate
  recorded it. Runs never push: engine branches are pushed by the run broker. Three layers now take that away:
  - `templates/scripts/claude-with-retry.sh.tmpl` runs each attempt with no push credential: git's
    `credential.helper` emptied, `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS` and `SSH_ASKPASS` set to
    `/usr/bin/false`, every `https://`, `http://`, `ssh://`, `git://` and `git@` push URL rewritten to
    `scout-run-no-push://` (`url.….pushInsteadOf`), `GH_TOKEN`, `GITHUB_TOKEN`, `GH_ENTERPRISE_TOKEN` and
    `GITHUB_ENTERPRISE_TOKEN` unset, and `GH_CONFIG_DIR` an empty folder of its own (gh has no login). The
    wrapper's own processes (the run broker, its drain, `budget record-attempt`) and the runner after it
    (`delegate sync`) keep their environment.
  - The write sandbox (`engine/scout/sandbox/profile.py`) denies reading, writing or moving gh's config folder,
    `~/.git-credentials`, `~/.config/git/credentials` and `~/.netrc` (under every home and
    `$XDG_CONFIG_HOME`), and starting any `git-credential-*` helper.
  - The run gate (`engine/scout/kb/egress.py`, judged by kb-read-gate through `engine/scout/kb/live_run.py`)
    refuses a run's network send (curl or wget with a body, an upload or a method other than GET or HEAD,
    httpie or xh body fields, nc, socat, telnet, FTP and SFTP, scp or rsync to another host, an inline
    program that posts), any gh subcommand that writes (`gh api` with a method other than GET or with `-f`,
    `-F` or `--input`, `gh api graphql`, and any group or subcommand it doesn't know), `git push`,
    `send-pack` and the `git-remote-*` helpers (also behind zsh's `ARGV0` and `exec -a`), and the credential
    reads (`gh auth token`, `gh auth status -t`, `git credential`, `git-credential-*`,
    `security find-*-password -w`, gh's and git's credential files, for the Read, Grep and Glob tools too).
    A KB path anywhere in a network command is a KB read. Read-only calls stay allowed (`curl -s https://…`,
    `gh pr view`, `gh pr list`, `gh api /repos/…`). `hooks/prefilter.sh` sends gh, httpie, xh, the raw-socket
    and FTP tools, `security`, a push, a credential helper and `ARGV0` to Python.
