- **Scout can ask for permission to control your terminal** (`Scout.entitlements`, `scripts/sparkle-release.sh`).
  Released builds run under the hardened runtime and lacked the Apple Events entitlement, so macOS refused the
  commands Scout sends to Terminal without ever asking you. This covers the Install and Sign in buttons in setup, and
  opening an action item in Terminal, iTerm2 or Ghostty. The app is now signed with that entitlement, so macOS can ask,
  and the question's wording mentions setup. Sparkle's helpers don't get it. `sparkle-release.sh sign` reads the
  entitlements back from the signed app and its helpers, and stops the release if the app lost it or a helper has it.
