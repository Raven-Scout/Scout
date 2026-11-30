- **A `directory` branch for Anthropic's plugin directory.** A new workflow,
  `.github/workflows/directory-branch.yml`, adds a commit to the `directory` branch on every push to
  `stable`. Each commit has `stable`'s tree minus the engine's test suite (`plugin/engine/tests/`), which
  nothing reads at runtime. On the full `stable` branch the directory's checks time out: `plugin/` holds
  1,153 files there and 405 without the tests. The branch only moves forward, and each commit names the
  `stable` commit it came from. Marketplace installs still follow `stable`.
