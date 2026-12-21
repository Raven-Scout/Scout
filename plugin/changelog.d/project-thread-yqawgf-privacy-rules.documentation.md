- **The privacy filter's rules are written down and checked on generated cases** (`engine/scout/kb/privacy.py`,
  `engine/tests/unit/test_privacy_properties.py`). Eleven rules the classifier and `visible_to` always keep
  (fail closed, private and local-only notes are never shared, marking a note private or narrowing the overlay
  never shows it to more readers, readers nest, some files reach no delegate under any grant, …) now sit in
  the module docstring, and a seeded property test checks each on thousands of cases built from the privacy
  corpus. One known gap is pinned as an expected failure: an unpromoted agent note under a case-variant
  `from-agents/` folder is hidden from autonomous runs but shown to delegates. No label changes.
