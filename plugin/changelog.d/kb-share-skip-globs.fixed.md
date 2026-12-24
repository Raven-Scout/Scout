- **The nightly KB pass checks each sharing default on its own, and no longer stops for globs that can't match a
  source note** (#570; `engine/scout/kb/structure.py`). A wildcard entry in `privacy.federation_defaults` could
  hide a person-scoped one listed after it, so the pass picked a page it should have skipped. And `*.md` or
  `knowledge-base/*.md` counted as sharing source notes, which kept the pass from running at all.
