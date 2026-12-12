- **VoiceOver names the app's icon-only menus on macOS 27.** The action items page's ⋯ menu ("More"), the copy-format
  menus beside Copy in selection mode and on an action item ("Copy format"), an action item's "More ways to launch
  in Claude" menu and a Lab thread's ⋯ menu had an `accessibilityLabel` on a symbol, which macOS 27 announces by
  the symbol's own name ("go down"). Each is now named by an icon-only label and looks the same.
- **A failed step in first-launch setup reads its log to VoiceOver on macOS 27.** A selectable log added
  nothing to the step's combined label there, so the step read only its status and name. The label now spells out
  the status, the name and the log.
- The app's accessibility tests read the tree out of process, through the API VoiceOver uses, instead of the
  in-process `accessibility…` methods, which could pass on a name VoiceOver never reads.
