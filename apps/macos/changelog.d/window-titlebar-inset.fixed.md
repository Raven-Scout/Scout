- **A page no longer pushes the window's top under the title bar** (`Shell/PageFitsWindowHeight.swift`). A
  page with a line of text held to its full height outside its scroll view made the main window's split
  view taller than the window, which then showed its middle: the page title sat under the window's
  "Scout", the sidebar's first rows under its close, minimise and zoom buttons, and the status bar was
  gone. The detail column now asks for no minimum height, so every page lays out inside the window.
