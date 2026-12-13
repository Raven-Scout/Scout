- **A run that was queued behind another run shows as a lock wait, not a failure** (`Scout/Health/RunLedger.swift`).
  The engine now queues a run that loses its wait for the session lock and records it as `queued` until it runs
  (#936). The Control Center reads that row like a lock skip: it isn't flagged for attention. Older app builds
  show a `queued` row as a failed run; update the app with the engine.
