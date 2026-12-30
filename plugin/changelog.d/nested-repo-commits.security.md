- **Scout leaves git repositories inside the vault alone** (`engine/scout/sandbox/broker.py`,
  `engine/scout/kb/git_io.py`). A scheduled run's commit that names such a repository, a path in one or a folder that
  holds one is refused, with a message to name the other files instead. Scout's own checks for changes in the vault no
  longer look inside them.
