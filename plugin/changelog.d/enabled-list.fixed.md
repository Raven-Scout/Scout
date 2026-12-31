- **`connectors.enabled` written as text no longer switches every tool off** (`engine/scout/scripts/bootstrap.py`,
  `engine/scout/scripts/bootstrap_doctor.py`). With `enabled: slack, linear` instead of a list, an update read one
  connector per letter, saved that over your setting, took the sections of every connected tool out of Scout's
  instructions, and the doctor said green. The update now stops and says to write a list, and the doctor warns.
