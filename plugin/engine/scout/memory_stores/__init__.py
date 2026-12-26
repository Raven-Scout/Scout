"""Memory stores: what one of the owner's agents may see of the vault, kept in the agent's own memory.

- :mod:`scout.memory_stores.record`: ``MemoryRecord``, the one shape every store is handed.
- :mod:`scout.memory_stores.build`: the records of one delegate's view of the vault.
- :mod:`scout.memory_stores.store`: the contract a store implements.
- :mod:`scout.memory_stores.folder`: the first store, a plain folder of markdown files.
- :mod:`scout.memory_stores.ids`: the ``scout_id`` a note keeps through renames.
- :mod:`scout.memory_stores.state`: each binding and its ledger, signed, in the vault's ``.scout-state``.
- :mod:`scout.memory_stores.sync`: ``scoutctl memory bind | sync | status | unbind``.

Nothing here runs unless the owner binds a store: no schedule, hook or run calls it. The user's page is
``docs/memory-stores.md``.
"""
