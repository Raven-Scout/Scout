- **VoiceOver reads a quote or callout's text again on macOS 27.** A selectable text adds nothing to a combined
  accessibility label there, so a callout in a card or note read "Warning: " and stopped. The block's label now
  spells out its kind, its title and its text as they show, without markdown.
- **The Knowledge Base note's ⋯ menu is named "Note actions" to VoiceOver on macOS 27**, where an
  `accessibilityLabel` on a menu left the button labelled with its symbol's own name, "More".
- The macOS 27 (Xcode 27) test job's focus checks wait for a list's focus state to follow its focus view instead
  of a fixed pause, which a slow runner outran.
