- **Repo sync no longer uploads files your privacy list meant to keep home** (`engine/scout/repo_sync.py`).
  A list with the wrong shape, such as `local_only_add: "people/**"` or one with a bare number in it, was ignored
  without a word, and of a list written twice only the last counted. Now sync, link and agents' mirrors refuse until it's fixed, and the doctor names it.
