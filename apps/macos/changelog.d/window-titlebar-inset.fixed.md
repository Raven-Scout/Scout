- **The window's top no longer slides under the title bar** (`Shell/PageFitsWindowHeight.swift`). While
  "Scout X is ready" showed above the page, or on a page with a line of text held to its full height
  outside its scroll view, the main window's split view grew taller than the window, which then showed
  its middle: the page title sat under the window's "Scout", the sidebar's first rows under its close,
  minimise and zoom buttons, and the status bar was gone. The detail column, banner included, now asks
  for no minimum height, so every page lays out inside the window.
