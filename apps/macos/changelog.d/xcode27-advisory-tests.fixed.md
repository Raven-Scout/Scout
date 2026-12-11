- **VoiceOver reads the text of a card's context note on macOS 27 again.** A selectable text adds nothing to a
  combined accessibility label there, so a callout in a card's context note read "Warning: " and stopped, and a
  task-list row read only "Not done". A quote or callout's label now spells out its kind, its title and its text,
  and a task row's label its text, as they show, without markdown.
- **The Knowledge Base note's ⋯ menu is named "Note actions" to VoiceOver on macOS 27**, where an
  `accessibilityLabel` on a menu left the button labelled with its symbol's own name, "More".
- The macOS 27 (Xcode 27) test job's focus checks wait for a list's focus state to follow its focus view instead
  of a fixed pause, which a slow runner outran.
