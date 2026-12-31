- **Copies of key files stay on your computer too** (`engine/scout/repo_sync.py`). Repo sync and the agents' copies of
  the notes leave out a copy an editor or a person made of a key file, such as `.mcp.json.bak`, and more kinds of key
  files (`id_ed25519`, `.netrc`, `.p12`). If one is already in the synced copy, the next sync takes it out of the
  current files; its history keeps it, so replace that key.
