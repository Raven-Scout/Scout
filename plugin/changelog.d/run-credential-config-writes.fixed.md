- **A scheduled run can't change the owner's aws, docker, gpg, kubectl or gcloud config any more**
  (`engine/scout/kb/hook_paths.py`, `engine/scout/sandbox/profile.py`, `engine/scout/hooks/kb_read_gate.py`). A run
  could write `~/.aws`, `~/.docker`, `~/.gnupg`, `~/.kube`, `~/.config/gcloud`, `~/.netrc` and `~/.git-credentials`,
  and what it planted there (an aws `credential_process`, docker's `credsStore`, `credHelpers`,
  `cliPluginsExtraDirs` or a CLI plugin, gpg's `pinentry-program`, a kubeconfig `exec` plugin) would run as the owner,
  outside the sandbox, on their next use of that tool. Both layers now refuse those writes, as they already did for
  `~/.ssh` and `~/.config/gh`: the kernel profile denies them, and the KB read gate refuses a Bash write or a Write or
  Edit there with a plain message. The same holds where `$AWS_CONFIG_FILE`, `$AWS_SHARED_CREDENTIALS_FILE`,
  `$DOCKER_CONFIG`, `$GNUPGHOME`, `$KUBECONFIG` or `$CLOUDSDK_CONFIG` in the run's environment move one.
- **A scheduled run can't read more of the owner's credential stores** (`engine/scout/kb/hook_paths.py`,
  `engine/scout/kb/live_run.py`, `hooks/prefilter.sh`): `~/.git-credentials`, git's credential store under
  `~/.config/git` (or `$XDG_CONFIG_HOME/git`), `~/.kube` and `~/.config/gcloud` join the credential files a run can't
  read or send, in the kernel and the KB read gate, as do the stores those variables move. Runs can still list the
  folders. `~/Library/Keychains` stays readable and writable: `gh` keeps its login in the login keychain, and the
  `security` program reads and updates the keychain file in its own process, so denying it would cut a run's `gh`
  off from GitHub.
