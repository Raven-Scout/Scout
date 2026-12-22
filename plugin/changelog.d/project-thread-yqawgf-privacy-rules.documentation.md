- **The privacy filter's rules are written down and checked on generated cases**
  (`engine/scout/kb/privacy.py`, `engine/tests/unit/test_privacy_properties.py`). Fourteen rules the
  classifier and `visible_to` keep (fail closed, a private note reaches only the owner, the owner's runs and
  the delegates granted it, private and local-only notes are never shared, marking a note private or
  narrowing the overlay never shows it to more readers, some files reach no delegate under any grant, …) now
  sit in the module docstring, and a seeded property test checks each on generated cases built from the
  privacy corpus. The two places where the code didn't keep a rule are fixed in this release (see Security).
