- **A vault can sync with a git repository of your own, without Agnes** (`scoutctl repo link --git-remote <address>`,
  `engine/scout/git_host.py`). Use a private GitHub repository, one on your own server, or a folder on a drive.
  `scoutctl repo sync` then works as it does with Agnes: it brings home commits made there, and pushes the vault's new work.
  - Nothing in a git repository keeps a note from whoever can read it, so private notes, `scout-config.yaml` and
    everything that is local-only stay on this computer. Each sync sends one commit, never the versions in between.
  - Scout checks at every sync that a GitHub repository is private and shared with nobody. For another server you
    confirm that once, with `--confirm-private-remote`.
  - Nothing written on the remote can change `scout-config.yaml`, or replace or remove a private or local-only note.
    Sync reports a write like that and takes it off the remote's current files.
  - `scoutctl repo preview --git-remote` shows what would upload before you link, and `scoutctl repo local-only` shows
    the local-only paths the link keeps home.
